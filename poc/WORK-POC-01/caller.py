import runner


def execute(svc, req, token):
    try:
        return svc.execute(req, token)
    except ConnectionError:
        # SQL мог выполниться, поэтому только сверка и никакого повторного запуска
        return _reconcile(svc, req.execution_id, token)


def _reconcile(svc, execution_id, token):
    try:
        result = svc.get(execution_id, token)
    except (ConnectionError, runner.Rejected):
        result = None
    return result or runner.Result("unknown")
