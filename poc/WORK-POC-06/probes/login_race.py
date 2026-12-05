"""Вход, уже прошедший проверку LOGIN, против NOLOGIN и переименования базы."""

import threading
import time

import cluster

VISIBLE = "SELECT count(*) FROM pg_stat_activity WHERE usename = %s"


def main():
    pg = cluster.Cluster()
    pg.bootstrap()
    env = pg.create_env()
    out = {}

    def login():
        opts = {"options": "-c post_auth_delay=4", "connect_timeout": 20}
        out["conn"] = cluster.connect(env.db, env.role, env.password, **opts)

    thread = threading.Thread(target=login)
    thread.start()
    time.sleep(1.5)
    with pg.provisioner() as conn:
        conn.execute(f"ALTER ROLE {env.role} NOLOGIN")
        print("backends visible by role after NOLOGIN:", conn.execute(VISIBLE, [env.role]).fetchone()[0])
        start = time.monotonic()
        try:
            conn.execute(f"ALTER DATABASE {env.db} RENAME TO {env.db}_frz")
            print("rename succeeded")
        except Exception as err:
            print(f"rename refused after {time.monotonic() - start:.1f} s: {type(err).__name__}")
    thread.join()
    out["conn"].execute("CREATE TABLE agro.leak (n int)")
    print("write after NOLOGIN succeeded")


if __name__ == "__main__":
    main()
