"""Tools tab: the fridge (pantry + shopping list) and alarms / timers."""
from urllib.parse import unquote

from starlette.testclient import TestClient

from homebase import alarms, config, context, db, pantry, tools
from homebase.main import app


# ---- fridge -------------------------------------------------------------------------------------

def test_change_creates_sets_and_never_goes_negative():
    r = pantry.change("Eggs", delta=6)
    assert r["qty"] == 6 and r["cat"] == "protein" and r["unit"] == ""
    assert pantry.change("eggs", delta=-2)["qty"] == 4          # same item, any letter case
    assert pantry.change("Eggs", delta=-10)["qty"] == 0         # ran out, kept at 0
    assert pantry.change("Eggs", qty=12)["qty"] == 12
    assert len(pantry.items()) == 1


def test_categories_are_guessed_and_a_picked_one_sticks():
    assert pantry.guess_cat("frozen chicken nuggets") == "frozen"
    assert pantry.guess_cat("速冻饺子") == "frozen"
    assert pantry.guess_cat("酱油") == "condiments"
    assert pantry.guess_cat("Greek yogurt") == "protein"
    assert pantry.guess_cat("mystery box") == "other"
    pantry.change("mystery box", delta=1)
    r = pantry.change("mystery box", delta=1, cat="snacks")
    assert r["cat"] == "snacks" and r["cat_fixed"] == 1


def test_bad_values_are_refused():
    for kw in ({"name": ""}, {"name": "x", "cat": "spaceship"}, {"name": "x", "qty": 1e6}):
        try:
            pantry.change(**kw)
        except ValueError:
            continue
        raise AssertionError(kw)


def test_every_real_change_is_logged_for_the_assistant():
    pantry.change("Bread", delta=1, by="user")
    pantry.change("Bread", delta=-1, by="assistant")
    pantry.change("Bread", qty=0, by="assistant")                # no change → no log line
    log = pantry.recent_changes()
    assert len(log) == 2 and "you: Bread 1 → 0" in log[1] and "user: Bread 0 → 1" in log[0]


def test_split_amount():
    assert pantry.split_amount("tomatoes 3") == ("tomatoes", 3.0, "")
    assert pantry.split_amount("番茄 3 个") == ("番茄", 3.0, "个")
    assert pantry.split_amount("eggs x12") == ("eggs", 12.0, "")
    assert pantry.split_amount("green onions") == ("green onions", None, "")


def test_shopping_check_off_adds_to_fridge_and_undo_takes_it_back():
    s = pantry.shop_add("Milk 2 cartons")
    assert (s["name"], s["qty"], s["unit"]) == ("Milk", 2, "cartons")
    assert pantry.shop_add("milk")["id"] == s["id"]             # not twice on the list
    pantry.shop_done(s["id"], True)
    assert pantry.find("Milk")["qty"] == 2 and pantry.find("Milk")["unit"] == "cartons"
    pantry.shop_done(s["id"], False)
    assert pantry.find("Milk")["qty"] == 0


def test_buying_something_checks_it_off_the_list():
    s = pantry.shop_add("Bananas")
    pantry.change("bananas", delta=6)
    assert pantry.shop_get(s["id"])["done"] == 1


def test_shopping_list_to_one_todo():
    assert pantry.shop_to_todo() is None
    pantry.shop_add("eggs 12")
    pantry.shop_add("milk")
    t = pantry.shop_to_todo()
    assert t["title"] == "Groceries: eggs 12, milk"


def test_assistant_sees_the_fridge_only_when_talking_about_food():
    pantry.change("Tofu", delta=2)
    pantry.shop_add("rice")
    assert pantry.context_block("what's on my calendar tomorrow?") == ""
    block = pantry.context_block("what should I cook tonight?")
    assert "Tofu 2" in block and "Shopping list: rice" in block
    assert "Tofu" in pantry.context_block("is there any tofu left")       # names count too
    assert "Tofu" in context.context_block("我晚饭吃什么")[0]


def test_tools_update_pantry_and_shopping_list():
    r = tools.run("update_pantry", {"items": [{"name": "Eggs", "delta": 6}, {"name": "Milk", "set": 1, "unit": "carton"}]})
    assert r["ok"] and r["message"] == "fridge: Eggs 0→6, Milk 0→1"
    r = tools.run("update_pantry", {"items": [{"name": "eggs", "delta": -2}]})
    assert r["message"] == "fridge: Eggs 6→4" and pantry.find("Eggs")["updated_by"] == "assistant"
    r = tools.run("add_to_shopping_list", {"items": [{"name": "Tomatoes", "qty": 3}]})
    assert r["ok"] and "Tomatoes 3" in r["message"]
    assert not tools.run("update_pantry", {"items": []})["ok"]


def test_fridge_routes():
    with TestClient(app) as c:
        f = c.get("/api/fridge").json()
        assert f["items"] == [] and f["quick"] == [] and "frozen" in f["cats"]
        f = c.post("/api/fridge", json={"name": "Eggs", "delta": 1}).json()
        eid = f["items"][0]["id"]
        assert c.post("/api/fridge", json={"name": "Eggs", "qty": "abc"}).status_code == 400
        f = c.post("/api/fridge/shop", json={"name": "番茄 3 个"}).json()
        sid = f["shopping"][0]["id"]
        f = c.post(f"/api/fridge/shop/{sid}", json={"action": "done"}).json()
        assert any(i["name"] == "番茄" and i["qty"] == 3 for i in f["items"])
        assert c.post(f"/api/fridge/shop/{sid}", json={"action": "fly"}).status_code == 400
        assert c.post("/api/fridge/shop/todo").status_code == 400            # nothing open left
        assert c.delete(f"/api/fridge/{eid}").json()["items"][0]["name"] == "番茄"


def test_quick_add_buttons_are_the_users_own():
    assert pantry.quick_list() == []                         # no ready-made buttons any more
    pantry.change("Oat milk", qty=1, unit="carton")
    q = pantry.quick_add("oat milk")
    assert (q["name"], q["unit"], q["source"]) == ("Oat milk", "carton", "user")
    assert pantry.quick_add("Oat Milk")["id"] == q["id"]     # not twice
    assert pantry.quick_add("鸡蛋")["unit"] == "个"           # a common food gets its usual unit
    pantry.quick_remove(q["id"])
    assert [x["name"] for x in pantry.quick_list()] == ["鸡蛋"]
    try:
        pantry.quick_add("  ")
    except ValueError:
        pass
    else:
        raise AssertionError


def _bought_on(name, days_ago):
    from datetime import datetime, timedelta, timezone
    at = (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()
    db.execute("INSERT INTO pantry_log(name, before, after, by, at) VALUES (?,?,?,?,?)", (name, 0, 1, "user", at))


def test_bought_on_three_different_days_becomes_a_button():
    for _ in range(5):                                       # tapping + five times today = one day
        pantry.change("Yogurt", delta=1)
    assert pantry.buy_days("Yogurt") == 1 and pantry.quick_list() == []
    _bought_on("Yogurt", 3)
    pantry.change("Yogurt", delta=-5)                        # eating doesn't count
    assert pantry.quick_list() == []
    _bought_on("Yogurt", 9)
    pantry.change("yogurt", delta=1)                         # the 3rd day it went up
    q = pantry.quick_list()
    assert [(x["name"], x["source"]) for x in q] == [("Yogurt", "auto")]


def test_a_removed_button_does_not_come_back_by_itself():
    for d in (1, 2, 3):
        _bought_on("Chips", d)
    pantry.change("Chips", delta=1)
    qid = pantry.quick_list()[0]["id"]
    pantry.quick_remove(qid)
    _bought_on("Chips", 5)
    pantry.change("Chips", delta=1)
    assert pantry.quick_list() == []
    assert pantry.quick_add("Chips")["source"] == "user" and len(pantry.quick_list()) == 1   # but can be re-added by hand


def test_quick_routes():
    with TestClient(app) as c:
        f = c.post("/api/fridge/quick", json={"name": "Oat milk", "unit": "carton"}).json()
        qid = f["quick"][0]["id"]
        assert f["auto_quick_days"] == 3
        assert c.post("/api/fridge/quick", json={"name": ""}).status_code == 400
        assert c.delete(f"/api/fridge/quick/{qid}").json()["quick"] == []


# ---- alarms & timers -----------------------------------------------------------------------------

def test_alarm_and_timer_cards():
    a = alarms.add("alarm", at="7:30", label="Wake | up")
    assert a["at"] == "07:30" and a["label"] == "Wake up" and a["set_at"] is None
    assert unquote(a["url"]) == "shortcuts://run-shortcut?name=Homebase Alarm&input=text&text=07:30 Wake up"
    tm = alarms.add("timer", minutes=25, label="pasta")
    assert unquote(tm["url"]).endswith("name=Homebase Timer&input=text&text=25 pasta")
    assert alarms.add("alarm", at="07:30")["duplicate"]                   # asked twice → one card
    assert alarms.mark_set(a["id"])["set_at"]
    line = alarms.context_line()
    assert "alarm 07:30 “Wake up”" in line and "set on the phone" in line and "NOT set" in line


def test_bad_alarms_are_refused():
    for kw in ({"kind": "alarm", "at": "25:00"}, {"kind": "alarm", "at": "soon"}, {"kind": "timer", "minutes": 0},
               {"kind": "nap"}):
        try:
            alarms.add(**kw)
        except (ValueError, TypeError):
            continue
        raise AssertionError(kw)


def test_shortcut_names_come_from_settings():
    db.set_setting("alarm_shortcut", "My Alarm")
    assert "name=My%20Alarm" in alarms.add("alarm", at="06:00")["url"]


def test_alarm_tools_and_routes():
    r = tools.run("set_alarm", {"time": "6:45", "label": "Gym"})
    assert r["ok"] and r["message"] == "⏰ 06:45 · Gym" and r["alarm"]["kind"] == "alarm"
    r = tools.run("start_timer", {"minutes": 10})
    assert r["message"] == "⏱ 10 min"
    with TestClient(app) as c:
        lst = c.get("/api/alarms").json()["alarms"]
        assert len(lst) == 2
        r = c.post("/api/alarms", json={"kind": "timer", "minutes": 5, "label": "tea"}).json()
        aid = r["alarm"]["id"]
        assert c.post(f"/api/alarms/{aid}").json()["alarm"]["set_at"]
        assert len(c.delete(f"/api/alarms/{aid}").json()["alarms"]) == 2
        assert c.post("/api/alarms", json={"kind": "alarm", "at": "99:99"}).status_code == 400
        assert c.put("/api/settings", json={"alarm_shortcut": ""}).status_code == 400
        assert c.put("/api/settings", json={"timer_shortcut": "Kitchen timer"}).json()["timer_shortcut"] == "Kitchen timer"


def test_mock_model_uses_the_new_tools():
    config.MOCK_LLM = True
    with TestClient(app) as c:
        for text in ("alarm: 7:30 wake up", "timer: 25 pasta", "buy: eggs, milk", "ate: eggs 2"):
            c.post("/api/chat", json={"text": text})
    names = [r["tool_name"] for r in db.query("SELECT tool_name FROM messages WHERE role = 'tool' ORDER BY id")]
    assert names == ["set_alarm", "start_timer", "add_to_shopping_list", "update_pantry"]
    assert {s["name"] for s in pantry.shopping()} == {"eggs", "milk"}
