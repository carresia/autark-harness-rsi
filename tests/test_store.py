from collector.store import init_db, insert_events, load_events

EV = {"kind": "user.typed", "session_id": "s1", "dedupe_key": "u-1",
      "ts": "2026-11-28T11:00:00.000Z", "payload": {"text": "进行模块设计"}}

def test_insert_idempotent(tmp_path):
    conn = init_db(tmp_path / "e.db")
    assert insert_events(conn, [EV]) == 1
    assert insert_events(conn, [EV]) == 0                 # 重复解析零重复
    got = load_events(conn)
    assert got == [EV]

def test_reparse_appended_session_zero_duplicates(tmp_path):
    conn = init_db(tmp_path / "e.db")
    insert_events(conn, [EV])
    # 会话追加后整文件重解析：旧行同 uuid + 新行新 uuid
    ev2 = dict(EV, dedupe_key="u-2", payload={"text": "新增一条"})
    assert insert_events(conn, [EV, ev2]) == 1
    assert len(load_events(conn, kinds=["user.typed"])) == 2

def test_load_filters(tmp_path):
    conn = init_db(tmp_path / "e.db")
    insert_events(conn, [EV, dict(EV, kind="user.correction", session_id="s2", dedupe_key="u-9")])
    assert len(load_events(conn, kinds=["user.correction"])) == 1
    assert len(load_events(conn, session_id="s1")) == 1
