"""Storage-failure injection for tests, the Postgres form of SQLite RAISE(ABORT) triggers."""


def add_fault(db, name, table, message, action=None):
    """Fail every insert into ``table`` (only rows with ``action`` when given)."""
    condition = f"NEW.action = '{action}'" if action else "true"
    db.execute(
        f"CREATE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
        f"IF {condition} THEN RAISE EXCEPTION '{message}' USING ERRCODE = '23000'; END IF; "
        "RETURN NEW; END $$"
    )
    db.execute(
        f"CREATE TRIGGER {name} BEFORE INSERT ON {table} FOR EACH ROW EXECUTE FUNCTION {name}()"
    )


def drop_fault(db, name, table):
    db.execute(f"DROP TRIGGER {name} ON {table}")
    db.execute(f"DROP FUNCTION {name}()")
