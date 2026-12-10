import re
import secrets
import unicodedata
from datetime import timedelta
from uuid import UUID

from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, connection, transaction
from django.db.models import F, Q
from django.db.models.functions import Now
from django.utils import timezone
from django.utils.crypto import salted_hmac

from modules.audit import commands as audit
from modules.audit.contracts import USER, ObjectRef
from modules.identity import throttle
from modules.identity import totp as otp
from modules.identity.contracts import ROLES, NewReset, SessionData, ThrottleAttempt, TotpEnrollment
from modules.identity.exceptions import (
    Conflict,
    Forbidden,
    NotFound,
    Unauthenticated,
    ValidationError,
)
from modules.identity.models import PasswordResetToken, RoleAssignment, TotpDevice, User

# длинный пароль превращает Argon2 в способ нагрузить сервер
MAX_PASSWORD = 128
HIDDEN_CHARS = {"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"}
# без этих соединителей не записать часть имён на персидском и индийских языках
JOINERS = {"\u200c", "\u200d"}
# корейские заполнители невидимы, но Unicode считает их буквами
FILLERS = {"\u115f", "\u1160", "\u3164", "\uffa0"}
SOFT_HYPHEN = "\u00ad"
# точка не даёт чужому счётчику совпасть со счётчиками входа и регистрации
MODULE_KIND = re.compile(r"[a-z_]+\.[a-z_]+")
RESET_TTL = timedelta(hours=24)


def register(actor, email, password, full_name):
    """Регистрация студента; ответ одинаков для нового и занятого email."""
    user = _new_user(_normalize(email), password, full_name)
    throttle.reserve(actor, "register", actor.client_addr or "", settings.REGISTER_LIMIT)
    # хеш считается и для занятого email, иначе его выдаёт время ответа
    user.password = make_password(password)
    with transaction.atomic():
        # занятый email не должен ронять INSERT: сервер БД пишет упавший запрос в лог вместе с хешем
        User.objects.bulk_create([user], ignore_conflicts=True)
        if User.objects.filter(uuid=user.uuid).exists():
            _audit(actor, "user.registered", user, "самостоятельная регистрация")


def authenticate(actor, email, password, totp):
    """Проверяет пароль, а у сотрудника ещё и TOTP; сессию по результату создаёт веб-слой."""
    email = _normalize(email)
    attempts = _reserve_login(actor, email)
    user = _check_password(email, password)
    with transaction.atomic():
        if user.is_staff_account and not _accept_totp(user, totp):
            raise Unauthenticated("invalid credentials")
        _refund(attempts)
        _audit(actor, "user.authenticated", user, "вход")
    return SessionData(user.uuid, user.session_epoch, mfa_passed=user.is_staff_account)


def assign_role(actor, user, role, scope):
    _require_admin(actor)
    scope_type, scope_uuid = _check_role(role, scope)
    if role == "admin" and scope:
        raise ValidationError("роль admin выдаётся без области")
    with transaction.atomic():
        target = _get_user(uuid=user)
        _grant(target, role, scope_type, scope_uuid, User.objects.get(uuid=actor.user_uuid))
        data = _role_data(role, scope_type, scope_uuid)
        _audit(actor, "role.assigned", target, "назначение роли администратором", data)


def revoke_role(actor, user, role, scope):
    """Действует со следующего запроса: роли читаются из БД при построении контекста."""
    _require_admin(actor)
    scope_type, scope_uuid = _check_role(role, scope)
    with transaction.atomic():
        target = _get_user(uuid=user)
        active = RoleAssignment.objects.filter(
            user=target, role=role, scope_type=scope_type, scope_uuid=scope_uuid, revoked_at=None
        )
        if not active.update(revoked_at=Now(), updated_at=Now(), version=F("version") + 1):
            raise Conflict("role is not assigned")
        data = _role_data(role, scope_type, scope_uuid)
        _audit(actor, "role.revoked", target, "отзыв роли администратором", data)


def issue_password_reset(actor, user):
    """Токен виден только в ответе; область преподавателя проверяет вызывающий workflow."""
    if not (actor.mfa_passed and (actor.is_admin or actor.has_role("teacher"))):
        raise Forbidden("teacher or admin with MFA is required")
    target = User.objects.filter(uuid=user, status=User.Status.ACTIVE).first()
    if target is None:
        raise NotFound("user not found")
    # сотруднику ссылку выдаёт только админ, обычной учётной записи только преподаватель
    if not (actor.is_admin if target.is_staff_account else actor.has_role("teacher")):
        raise Forbidden("this account kind is reset by another role")
    with transaction.atomic():
        # блокировка строки пользователя не даёт двум выдачам оставить два действующих токена
        User.objects.select_for_update().get(pk=target.pk)
        now = timezone.now()
        _expire_resets(target)
        token = secrets.token_urlsafe(32)
        row = PasswordResetToken.objects.create(
            user=target,
            token_hash=_token_hash(token),
            issued_by=User.objects.get(uuid=actor.user_uuid),
            expires_at=now + RESET_TTL,
        )
        data = {"reset_uuid": str(row.uuid), "expires_at": row.expires_at.isoformat()}
        _audit(actor, "password.reset_issued", target, "выдача ссылки сброса пароля", data)
    return NewReset(row.uuid, token, row.expires_at)


def reset_password(actor, token, password):
    """Одно условное обновление used_at решает гонку: проигравший получает conflict."""
    row = _live_token(token)
    if row is None:
        raise Conflict("reset link is not valid")
    _check_new_password(row.user, password)
    with transaction.atomic():
        # тот же порядок блокировок, что при смене из настроек: сначала пользователь, потом ссылки
        User.objects.select_for_update().filter(pk=row.user_id).first()
        won = PasswordResetToken.objects.filter(pk=row.pk, used_at=None, expires_at__gt=Now()).update(used_at=Now())
        if not won:
            raise Conflict("reset link is not valid")
        changed = User.objects.filter(pk=row.user_id, status=User.Status.ACTIVE).update(
            password=make_password(password),
            session_epoch=F("session_epoch") + 1,
            updated_at=Now(),
            version=F("version") + 1,
        )
        if not changed:
            raise Conflict("reset link is not valid")
        _audit(actor, "password.reset_used", row.user, "смена пароля по ссылке", {"reset_uuid": str(row.uuid)})


def bootstrap_admin(actor, email):
    """Первая роль admin; только для служебного запуска, веб-доступа нет."""
    with transaction.atomic():
        with connection.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(hashtext('identity.bootstrap_admin'))")
        if RoleAssignment.objects.filter(role="admin", scope_type=None, revoked_at=None).exists():
            raise Conflict("admin already exists")
        target = _get_user(email=_normalize(email))
        _grant(target, "admin", None, None, None)
        _audit(actor, "role.bootstrapped", target, "первый администратор", _role_data("admin", None, None))


def enroll_totp(actor, email, password):
    """Новый секрет сотруднику без подтверждённого устройства; прежний неподтверждённый заменяется."""
    email = _normalize(email)
    user = _check_staff(actor, email, password)
    secret = otp.new_secret()
    with transaction.atomic():
        # как и в register, гонка не должна вызывать ошибку БД с шифртекстом секрета в логе
        TotpDevice.objects.bulk_create([TotpDevice(user=user, secret_encrypted="")], ignore_conflicts=True)
        device = TotpDevice.objects.select_for_update().get(user=user)
        if device.confirmed_at:
            raise Conflict("device is already confirmed")
        device.secret_encrypted = otp.encrypt(secret)
        device.save()
        _audit(actor, "totp.enrolled", user, "привязка устройства по паролю")
    return TotpEnrollment(secret, otp.uri(secret, user.email))


def confirm_totp(actor, email, password, totp):
    email = _normalize(email)
    attempts = _reserve_login(actor, email)
    user = _check_password(email, password)
    if not user.is_staff_account:
        raise Unauthenticated("invalid credentials")
    device = TotpDevice.objects.filter(user=user).first()
    if device is None or device.confirmed_at:
        _refund(attempts)
        raise Conflict("nothing to confirm")
    step = otp.match_step(otp.decrypt(device.secret_encrypted), totp)
    if step is None:
        raise ValidationError("неверный код")
    with transaction.atomic():
        # секрет в условии: пока проверяли код, устройство могли привязать заново
        pending = TotpDevice.objects.filter(pk=device.pk, confirmed_at=None, secret_encrypted=device.secret_encrypted)
        if not pending.update(confirmed_at=Now(), last_used_step=step, updated_at=Now(), version=F("version") + 1):
            raise Conflict("device has changed")
        _refund(attempts)
        _audit(actor, "totp.confirmed", user, "подтверждение устройства")


def change_password(actor, current, new, totp):
    """Меняет свой пароль и закрывает другие сессии; возвращает новую эпоху для текущей."""
    user = User.objects.filter(
        uuid=actor.user_uuid, session_epoch=actor.session_epoch, status=User.Status.ACTIVE
    ).first()
    if user is None:
        raise Unauthenticated("session is no longer valid")
    _check_new_password(user, new)
    # счётчики общие со входом: из открытой сессии нельзя подбирать пароль в обход лимита
    attempts = _reserve_login(actor, user.email)
    if not (isinstance(current, str) and len(current) <= MAX_PASSWORD and user.check_password(current)):
        raise ValidationError("неверный пароль или код")
    with transaction.atomic():
        if user.is_staff_account and not _accept_totp(user, totp):
            raise ValidationError("неверный пароль или код")
        # проверка после кода: без него ответ подтверждал бы текущий пароль сотрудника
        same = new == current
        if same:
            transaction.set_rollback(True)
        else:
            _replace_password(actor, user, new)
            _refund(attempts)
    if same:
        _refund(attempts)
        raise ValidationError("новый пароль совпадает с текущим")
    return actor.session_epoch + 1


def _replace_password(actor, user, new):
    # эпоха в условии: из двух одновременных смен пройдёт одна
    changed = User.objects.filter(pk=user.pk, session_epoch=actor.session_epoch, status=User.Status.ACTIVE).update(
        password=make_password(new),
        session_epoch=F("session_epoch") + 1,
        updated_at=Now(),
        version=F("version") + 1,
    )
    if not changed:
        raise Conflict("password was changed in another session")
    _expire_resets(user)
    _audit(actor, "password.changed", user, "смена пароля из настроек")


def reserve_attempts(actor, wanted):
    """Занимает по попытке в счётчиках (kind, value, limit) другого модуля; вызывать вне его транзакции."""
    wanted = list(wanted)
    if not wanted or not all(_is_counter(*item) for item in wanted):
        raise ValidationError("неверное описание счётчика")
    return tuple(ThrottleAttempt(pk) for pk in throttle.reserve_all(actor, wanted))


def refund_attempts(actor, attempts):
    _refund([a.ref for a in attempts])


def _is_counter(kind, value, limit):
    return bool(MODULE_KIND.fullmatch(kind) and isinstance(value, str) and value and limit > 0)


def _expire_resets(user):
    now = timezone.now()
    PasswordResetToken.objects.filter(user=user, used_at=None, expires_at__gt=now).update(expires_at=now)


def _token_hash(token):
    return salted_hmac("identity.password_reset", token, algorithm="sha256").hexdigest()


def _live_token(token):
    if not isinstance(token, str) or not 20 <= len(token) <= 100:
        return None
    rows = PasswordResetToken.objects.select_related("user")
    now = timezone.now()
    row = rows.filter(token_hash=_token_hash(token), used_at=None, expires_at__gt=now).first()
    return row if row and row.user.status == User.Status.ACTIVE else None


def _check_new_password(user, password):
    if not isinstance(password, str) or len(password) > MAX_PASSWORD:
        raise ValidationError(f"пароль не длиннее {MAX_PASSWORD} символов")
    try:
        validate_password(password, user)
    except DjangoValidationError as err:
        raise ValidationError(" ".join(err.messages)) from err


def _normalize(email):
    if not isinstance(email, str) or "\x00" in email:
        return ""
    return email.strip().lower()


def _new_user(email, password, full_name):
    name = full_name.replace(SOFT_HYPHEN, "").strip() if isinstance(full_name, str) else ""
    if not name or len(name) > User._meta.get_field("full_name").max_length:
        raise ValidationError("укажите имя не длиннее 200 символов")
    # управляющими символами можно подделать то, что видит оператор в терминале
    if any(_is_hidden(ch) for ch in name):
        raise ValidationError("в имени есть недопустимые символы")
    # иначе проходят имена из одних невидимых знаков других категорий
    if not any(unicodedata.category(ch).startswith("L") for ch in name):
        raise ValidationError("в имени должна быть хотя бы одна буква")
    if not isinstance(password, str) or len(password) > MAX_PASSWORD:
        raise ValidationError(f"пароль не длиннее {MAX_PASSWORD} символов")
    user = User(email=email, full_name=name)
    try:
        validate_email(email)
        if len(email) > User._meta.get_field("email").max_length:
            raise ValidationError("слишком длинный email")
        validate_password(password, user)
    except DjangoValidationError as err:
        raise ValidationError(" ".join(err.messages)) from err
    return user


def _is_hidden(ch):
    return ch in FILLERS or (ch not in JOINERS and unicodedata.category(ch) in HIDDEN_CHARS)


def _reserve_login(actor, email):
    wanted = [("login", email, settings.LOGIN_FAILURE_LIMIT)]
    # сначала адрес: перебор по разным email не должен расходовать чужие лимиты
    if actor.client_addr:
        wanted.insert(0, ("login_addr", actor.client_addr, settings.LOGIN_ADDR_LIMIT))
    return throttle.reserve_all(actor, wanted)


def _refund(attempts):
    for attempt in attempts:
        throttle.refund(attempt)


def _check_password(email, password):
    if not isinstance(password, str) or len(password) > MAX_PASSWORD:
        password = ""
    user = User.objects.filter(email=email).first()
    if user is None:
        make_password(password)
    elif user.check_password(password) and user.is_active:
        return user
    raise Unauthenticated("invalid credentials")


def _check_staff(actor, email, password):
    attempts = _reserve_login(actor, email)
    user = _check_password(email, password)
    if not user.is_staff_account:
        raise Unauthenticated("invalid credentials")
    _refund(attempts)
    return user


def _accept_totp(user, code):
    device = TotpDevice.objects.filter(user=user, confirmed_at__isnull=False).first()
    if device is None:
        return False
    step = otp.match_step(otp.decrypt(device.secret_encrypted), code)
    if step is None:
        return False
    # условное обновление: из двух одновременных входов с одним кодом пройдёт один
    unused = Q(last_used_step=None) | Q(last_used_step__lt=step)
    rows = TotpDevice.objects.filter(unused, pk=device.pk)
    return bool(rows.update(last_used_step=step, updated_at=Now(), version=F("version") + 1))


def _require_admin(actor):
    if not (actor.is_admin and actor.mfa_passed):
        raise Forbidden("admin with MFA is required")


def _check_role(role, scope):
    if role not in ROLES:
        raise ValidationError("неизвестная роль")
    if scope is None:
        return None, None
    if not scope.type or len(scope.type) > 50 or not isinstance(scope.uuid, UUID):
        raise ValidationError("неверная область роли")
    return scope.type, scope.uuid


def _get_user(**lookup):
    user = User.objects.filter(**lookup).first()
    if user is None:
        raise NotFound("user not found")
    return user


def _grant(user, role, scope_type, scope_uuid, granted_by):
    try:
        with transaction.atomic():
            RoleAssignment.objects.create(
                user=user, role=role, scope_type=scope_type, scope_uuid=scope_uuid, granted_by=granted_by
            )
    except IntegrityError as err:
        raise Conflict("role is already assigned") from err
    User.objects.filter(pk=user.pk).update(is_staff_account=True, updated_at=Now(), version=F("version") + 1)


def _role_data(role, scope_type, scope_uuid):
    return {"role": role, "scope_type": scope_type, "scope_uuid": str(scope_uuid) if scope_uuid else None}


def _audit(actor, action, user, reason, data=None):
    audit.record(actor, action, ObjectRef(USER, user.uuid), reason, data or {})
