"""The fridge: what food the user has at home, and a shopping list.

* Quantities are real numbers ("eggs 6"); something used up stays in the list at 0, so it can be re-bought.
* The assistant changes it with tools when the user says they ate / bought something (update_pantry,
  add_to_shopping_list). Every real change is logged, so it can see "eggs 6 → 4 at 12:39" and doesn't
  take the same meal off twice.
* Checking an item off the shopping list adds it to the fridge; buying something also checks off the
  matching shopping item.
* The assistant only sees the fridge when the conversation is about food (see `context_block`).
* Quick-add buttons are the user's own; anything bought on AUTO_QUICK_DAYS different days gets one by
  itself (unless the user removed that button before).
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from . import db, i18n, schedule

CATS = ("produce", "protein", "frozen", "staples", "snacks", "condiments", "other")
AUTO_QUICK_DAYS = 3          # bought on this many different days → it gets a quick-add button

# (English, 中文, unit en, unit zh, category) — common foods, used to guess a new item's group and unit
PRESETS = [
    ("Eggs", "鸡蛋", "", "个", "protein"), ("Milk", "牛奶", "carton", "盒", "protein"),
    ("Yogurt", "酸奶", "cup", "盒", "protein"), ("Cheese", "芝士", "pack", "包", "protein"),
    ("Chicken", "鸡肉", "pack", "盒", "protein"), ("Ground beef", "牛肉", "pack", "盒", "protein"),
    ("Tofu", "豆腐", "block", "块", "protein"),
    ("Apples", "苹果", "", "个", "produce"), ("Bananas", "香蕉", "", "根", "produce"),
    ("Tomatoes", "番茄", "", "个", "produce"), ("Onions", "洋葱", "", "个", "produce"),
    ("Potatoes", "土豆", "", "个", "produce"), ("Carrots", "胡萝卜", "", "根", "produce"),
    ("Lettuce", "生菜", "head", "颗", "produce"), ("Garlic", "大蒜", "head", "头", "produce"),
    ("Frozen dumplings", "速冻饺子", "bag", "袋", "frozen"), ("Frozen pizza", "冷冻披萨", "box", "盒", "frozen"),
    ("Ice cream", "冰淇淋", "tub", "盒", "frozen"),
    ("Rice", "米", "bag", "袋", "staples"), ("Pasta", "意面", "box", "包", "staples"),
    ("Bread", "面包", "loaf", "袋", "staples"), ("Instant noodles", "方便面", "pack", "包", "staples"),
    ("Cereal", "麦片", "box", "盒", "staples"),
    ("Chips", "薯片", "bag", "袋", "snacks"), ("Coffee", "咖啡", "bag", "袋", "snacks"),
    ("Soda", "汽水", "can", "罐", "snacks"),
    ("Soy sauce", "酱油", "bottle", "瓶", "condiments"), ("Cooking oil", "油", "bottle", "瓶", "condiments"),
    ("Salt", "盐", "", "袋", "condiments"), ("Sugar", "糖", "", "袋", "condiments"),
]

# words in a name that give its category away, checked in this order (frozen before meat: "frozen chicken")
_HINTS = [
    ("frozen", "frozen 速冻 冷冻 冰淇淋 雪糕 ice cream dumpling 饺子 汤圆 popsicle"),
    ("condiments", "sauce 酱 醋 vinegar 盐 salt sugar 糖 pepper 胡椒 spice 料 ketchup mayo 蚝油 oil"),
    ("snacks", "chip 薯片 cookie 饼干 candy 糖果 chocolate 巧克力 soda 可乐 汽水 juice 果汁 tea 茶 coffee 咖啡 "
               "snack 零食 nut 坚果 jerky 牛肉干 bar"),
    ("staples", "rice 米 noodle 面 pasta bread 面包 cereal 麦片 oat 燕麦 flour 粉 tortilla bagel"),
    ("protein", "egg 蛋 milk 奶 yogurt cheese 芝士 butter chicken 鸡 beef 牛 pork 猪 fish 鱼 shrimp 虾 tofu 豆腐 "
                "ham 火腿 sausage 肠 bacon steak 排 lamb 羊 turkey"),
    ("produce", "apple 苹果 banana 香蕉 berry 莓 grape 葡萄 orange 橙 lemon 柠檬 tomato 番茄 西红柿 onion 洋葱 "
                "potato 土豆 carrot 胡萝卜 lettuce 菜 spinach cabbage broccoli 西兰花 garlic 蒜 ginger 姜 pepper "
                "椒 mushroom 菇 cucumber 黄瓜 avocado fruit 果 veg"),
]


def guess_cat(name: str) -> str:
    low = name.strip().lower()
    for p in PRESETS:
        if low in (p[0].lower(), p[1]):
            return p[4]
    for cat, words in _HINTS:
        if any(w in low for w in words.split()):
            return cat
    return "other"


def preset_unit(name: str) -> str:
    low = name.strip().lower()
    for en, zh, u_en, u_zh, _ in PRESETS:
        if low == en.lower():
            return u_en
        if low == zh:
            return u_zh
    return ""


# ---- quick-add buttons ------------------------------------------------------------------------------

def quick_list() -> list[dict]:
    return db.query("SELECT * FROM quick_add WHERE hidden = 0 ORDER BY id")


def quick_add(name: str, unit: str = "") -> dict:
    name = re.sub(r"\s+", " ", (name or "").strip())[:60]
    if not name:
        raise ValueError("missing name")
    row = db.one("SELECT * FROM quick_add WHERE name = ? COLLATE NOCASE", (name,))
    if row:
        db.execute("UPDATE quick_add SET hidden = 0, source = 'user', unit = ? WHERE id = ?",
                   ((unit or row["unit"]).strip()[:12], row["id"]))
        return db.one("SELECT * FROM quick_add WHERE id = ?", (row["id"],))
    have = find(name)
    unit = (unit or (have["unit"] if have else "") or preset_unit(name)).strip()[:12]
    cur = db.execute("INSERT INTO quick_add(name, unit, source, created_at) VALUES (?,?,?,?)",
                     (have["name"] if have else name, unit, "user", db.now_iso()))
    return db.one("SELECT * FROM quick_add WHERE id = ?", (cur.lastrowid,))


def quick_remove(qid: int) -> None:
    # kept as hidden, so buying it again doesn't bring the button back by itself
    db.execute("UPDATE quick_add SET hidden = 1 WHERE id = ?", (qid,))


def buy_days(name: str) -> int:
    """On how many different (local) days the amount went up — tapping + three times in a row is one day."""
    tz = schedule.tz()
    rows = db.query("SELECT at FROM pantry_log WHERE name = ? COLLATE NOCASE AND after > before", (name,))
    return len({datetime.fromisoformat(r["at"]).astimezone(tz).date() for r in rows})


def _maybe_auto_quick(name: str, unit: str) -> None:
    if db.one("SELECT id FROM quick_add WHERE name = ? COLLATE NOCASE", (name,)):
        return                                  # already a button, or removed by the user
    if buy_days(name) >= AUTO_QUICK_DAYS:
        db.execute("INSERT INTO quick_add(name, unit, source, created_at) VALUES (?,?,?,?)",
                   (name, unit or "", "auto", db.now_iso()))


# ---- the fridge ------------------------------------------------------------------------------------

def _fmt(q: float) -> str:
    return str(int(q)) if float(q).is_integer() else f"{q:g}"


def items() -> list[dict]:
    return db.query("SELECT * FROM pantry ORDER BY qty = 0, cat, name COLLATE NOCASE")


def get(item_id: int) -> dict | None:
    return db.one("SELECT * FROM pantry WHERE id = ?", (item_id,))


def find(name: str) -> dict | None:
    return db.one("SELECT * FROM pantry WHERE name = ? COLLATE NOCASE", (name.strip(),))


def change(name: str, qty: float | None = None, delta: float | None = None, unit: str | None = None,
           cat: str | None = None, by: str = "user") -> dict:
    """Set (qty) or add (delta) an amount. Creates the item if it's new. Returns the row."""
    name = re.sub(r"\s+", " ", (name or "").strip())[:60]
    if not name:
        raise ValueError("missing name")
    if cat is not None and cat not in CATS:
        raise ValueError(f"category must be one of {', '.join(CATS)}")
    row = find(name)
    before = float(row["qty"]) if row else 0.0
    after = before
    if qty is not None:
        after = float(qty)
    elif delta is not None:
        after = before + float(delta)
    after = max(0.0, round(after, 2))
    if after > 9999:
        raise ValueError("that's too many")
    now = db.now_iso()
    if row:
        fields = {"qty": after, "updated_by": by, "updated_at": now}
        if unit is not None:
            fields["unit"] = unit.strip()[:12]
        if cat is not None:
            fields.update(cat=cat, cat_fixed=1)
        db.execute("UPDATE pantry SET " + ", ".join(f"{k} = ?" for k in fields) + " WHERE id = ?",
                   (*fields.values(), row["id"]))
        name = row["name"]
    else:
        db.execute("INSERT INTO pantry(name, qty, unit, cat, cat_fixed, updated_by, updated_at) VALUES (?,?,?,?,?,?,?)",
                   (name, after, (unit if unit is not None else preset_unit(name)).strip()[:12],
                    cat or guess_cat(name), 1 if cat else 0, by, now))
    if after != before:
        db.execute("INSERT INTO pantry_log(name, before, after, by, at) VALUES (?,?,?,?,?)", (name, before, after, by, now))
    row = find(name)
    if after > before:                      # bought some → it's off the shopping list, and maybe a quick-add button
        db.execute("UPDATE shopping SET done = 1, done_at = ? WHERE done = 0 AND name = ? COLLATE NOCASE", (now, name))
        _maybe_auto_quick(row["name"], row["unit"])
    return row


def delete(item_id: int) -> None:
    db.execute("DELETE FROM pantry WHERE id = ?", (item_id,))


def recent_changes(hours: int = 4) -> list[str]:
    since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    rows = db.query("SELECT * FROM pantry_log WHERE at >= ? ORDER BY id DESC LIMIT 8", (since,))[::-1]
    tz = schedule.tz()
    return [f"{datetime.fromisoformat(r['at']).astimezone(tz):%H:%M} {'you' if r['by'] == 'assistant' else 'user'}: "
            f"{r['name']} {_fmt(r['before'])} → {_fmt(r['after'])}" for r in rows]


# ---- shopping list --------------------------------------------------------------------------------

_QTY = re.compile(r"^(.*?)\s*[x×]?\s*(\d+(?:\.\d+)?)\s*([^\d\s]{0,8})$")


def split_amount(text: str) -> tuple[str, float | None, str]:
    """'tomatoes 3' / '番茄 3 个' / 'eggs x12' → (name, qty, unit)."""
    text = text.strip()
    m = _QTY.match(text)
    if m and m.group(1).strip():
        return m.group(1).strip(), float(m.group(2)), m.group(3).strip()
    return text, None, ""


def shopping(include_done_hours: int = 12) -> list[dict]:
    since = (datetime.now(timezone.utc) - timedelta(hours=include_done_hours)).isoformat()
    return db.query("SELECT * FROM shopping WHERE done = 0 OR done_at >= ? ORDER BY done, id", (since,))


def shop_add(name: str, qty: float | None = None, unit: str = "", source: str = "user") -> dict:
    if qty is None:
        name, qty, unit2 = split_amount(name)
        unit = unit or unit2
    name = re.sub(r"\s+", " ", (name or "").strip())[:60]
    if not name:
        raise ValueError("missing name")
    have = db.one("SELECT * FROM shopping WHERE done = 0 AND name = ? COLLATE NOCASE", (name,))
    if have:
        if qty:
            db.execute("UPDATE shopping SET qty = ?, unit = ? WHERE id = ?", (qty, unit or have["unit"], have["id"]))
        return db.one("SELECT * FROM shopping WHERE id = ?", (have["id"],))
    cur = db.execute("INSERT INTO shopping(name, qty, unit, source, created_at) VALUES (?,?,?,?,?)",
                     (name, qty, (unit or "")[:12], source, db.now_iso()))
    return db.one("SELECT * FROM shopping WHERE id = ?", (cur.lastrowid,))


def shop_get(sid: int) -> dict | None:
    return db.one("SELECT * FROM shopping WHERE id = ?", (sid,))


def shop_done(sid: int, done: bool) -> dict:
    """Checked off = bought: it goes into the fridge. Unchecking takes it back out."""
    s = shop_get(sid)
    if not s or bool(s["done"]) == done:
        return s
    amount = s["qty"] or 1
    if done:
        db.execute("UPDATE shopping SET done = 1, done_at = ? WHERE id = ?", (db.now_iso(), sid))
        row = find(s["name"])
        change(s["name"], delta=amount, unit=None if row else (s["unit"] or None))
    else:
        db.execute("UPDATE shopping SET done = 0, done_at = NULL WHERE id = ?", (sid,))
        if find(s["name"]):
            change(s["name"], delta=-amount)
    return shop_get(sid)


def shop_delete(sid: int) -> None:
    db.execute("DELETE FROM shopping WHERE id = ?", (sid,))


def _label(name: str, qty, unit: str) -> str:
    if not qty:
        return name
    return f"{name} {_fmt(qty)}{(' ' + unit) if unit and i18n.lang() != 'zh' else unit}"


def shop_to_todo() -> dict | None:
    """One todo with the whole open list (easier to check on the go than many)."""
    open_ = [s for s in shopping(0) if not s["done"]]
    if not open_:
        return None
    sep = "、" if i18n.lang() == "zh" else ", "
    title = i18n.t("shop_todo", items=sep.join(_label(s["name"], s["qty"], s["unit"]) for s in open_))
    return schedule.add_todo(title[:200], None)


# ---- what the assistant sees ------------------------------------------------------------------------

_FOOD = re.compile(
    r"\b(eat|ate|eating|cook|cooking|cooked|dinner|lunch|breakfast|snack|hungry|grocer\w*|fridge|food|meal|recipe|"
    r"buy|bought|shopping|drink|leftover\w*|order(?:ed)? (?:food|takeout)|takeout)\b|"
    r"吃|饭|菜|做饭|煮|饿|冰箱|买|食材|超市|早餐|午饭|晚饭|夜宵|零食|喝|外卖|剩", re.I)


def relevant(text: str) -> bool:
    if _FOOD.search(text or ""):
        return True
    low = (text or "").lower()
    names = [r["name"].lower() for r in db.query("SELECT name FROM pantry UNION SELECT name FROM shopping WHERE done = 0")]
    return any(len(n) >= 2 and n in low for n in names)


def context_block(user_text: str) -> str:
    """Only when the talk is about food — the fridge isn't something to bring up out of nowhere."""
    recent = " ".join(r["content"] for r in db.query(
        "SELECT content FROM messages WHERE role = 'user' ORDER BY id DESC LIMIT 3"))
    if not relevant(user_text + " " + recent):
        return ""
    have = [r for r in items() if r["qty"] > 0]
    out_ = [r["name"] for r in items() if r["qty"] == 0][:15]
    buy = [s for s in shopping(0) if not s["done"]]
    lines = ["The user's fridge & pantry (Tools → Fridge; change it with update_pantry when they say they ate, used "
             "up or bought something; mention it only when it helps):"]
    lines.append("Have: " + ("; ".join(_label(r["name"], r["qty"], r["unit"]) for r in have[:40]) or "nothing recorded"))
    if out_:
        lines.append("Ran out: " + ", ".join(out_))
    if buy:
        lines.append("Shopping list: " + ", ".join(_label(s["name"], s["qty"], s["unit"]) for s in buy))
    changes = recent_changes()
    if changes:
        lines.append("Changed recently (don't take the same meal off twice — 'going to eat it' then 'finished it' is "
                     "one meal): " + "; ".join(changes))
    return "\n".join(lines)
