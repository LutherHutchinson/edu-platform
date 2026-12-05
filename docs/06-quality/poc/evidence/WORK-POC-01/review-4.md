# Четвёртое ревью WORK-POC-01
Сокращённое изложение отчёта, переданного владельцем 2026-12-04. Охват: `db0cefb..7a65ce6`.

Вердикт: Failed, G1-01 оставить открытым.

Блокер, AC-007-07: при зависании уже открытого управляющего TCP-сеанса фоновый поток остаётся внутри `backend_alive()`. Новые соединения `runner_ctl` выполняли запросы около 6 с, а исходная мутация зафиксировалась после `unknown` и до `close()`. `connect_timeout` ограничивает только установку соединения. Сбой воспроизведён при доступном кластере, за пределами принятого ограничения.

Гонки фонового потока:
- `execute`: оба пути отправили остановку по одному pid, мутация выполнилась один раз
- `close`: ждал фоновый поток и вернулся только после разблокировки сеанса, у `join()` нет таймаута
- сброс: старая capability отклонена, новое поколение работает; отложенная остановка ушла по старому pid

Прогон ревьюера на PostgreSQL 18.6: целевой 27 из 27, три полных по 71 из 71, 24 теста документации, `check_docs.py`, Ruff; p95 подтверждённой остановки 128 мс.

## Фрагменты логов ревьюера
Исходные файлы из временного каталога ревьюера к моменту сохранения исчезли. Ниже вывод двух из них, прочитанный из этих файлов ранее; `measurements.log` не сохранился.

`stalled-before-close.log`:
```text
terminate failed: execution=37213701-e2d4-4892-b791-f8762247e4c6 err=OperationalError('simulated control outage')
backend state unknown: execution=37213701-e2d4-4892-b791-f8762247e4c6 err=OperationalError('simulated control outage')
blackhole: fresh control connections OK for 5.98s; orphan still active
blackhole: mutation committed while fresh control connections worked, before close
close: still waiting after 1.2s while connection is stalled
close: returned only after old TCP connection resumed
```

`reset-live.log`:
```text
terminate failed: execution=fd6a22b5-d341-410b-8b2c-8c483ca1e3ce err=OperationalError('simulated control outage')
backend state unknown: execution=fd6a22b5-d341-410b-8b2c-8c483ca1e3ce err=OperationalError('simulated control outage')
reset: delayed stop issued to old PID while new generation ran on distinct PID
```
