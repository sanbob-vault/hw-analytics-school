import pandas as pd

rows = [
    ["u1", "s1", "menu_open", "09:00", None],
    ["u1", "s1", "add_to_cart", "09:05", None],
    ["u1", "s2", "menu_open", "10:00", None],
    ["u1", "s2", "add_to_cart", "10:04", None],
    ["u1", "s2", "order_created", "10:10", "o1"],
    ["u1", None, "delivered", "11:10", "o1"],
    ["u2", "s3", "menu_open", "09:30", None],
    ["u2", "s3", "add_to_cart", "09:33", None],
    ["u2", "s3", "order_created", "09:42", "o2"],
    ["u2", None, "delivered", "10:15", "o2"],
    ["u2", None, "delivered", "10:16", "o2"],
    ["u3", "s4", "menu_open", "10:05", None],
    ["u3", "s4", "add_to_cart", "10:12", None],
    ["u3", "s4", "order_created", "10:30", "o3"],
    ["u3", None, "delivered", "11:45", "o3"],
    ["u4", "s5", "menu_open", "12:10", None],
    ["u4", "s5", "add_to_cart", "12:12", None],
    ["u4", "s5", "order_created", "12:15", "o4"],
    ["u4", None, "delivered", "12:50", "o4"],
    ["u5", "s6", "menu_open", "11:00", None],
]
events = pd.DataFrame(rows, columns=["user_id", "session_id", "event", "ts", "order_id"])
events["ts"] = pd.to_datetime("2026-12-07 " + events["ts"])
now = pd.Timestamp("2026-12-07 13:00")

# Заказы. Если доставка записана два раза, то берем первую
orders = events[events["event"] == "order_created"]
deliveries = events[events["event"] == "delivered"]
first_delivery = deliveries.groupby("order_id")["ts"].min()
orders = orders.rename(columns={"ts": "created"})
orders["delivered"] = orders["order_id"].map(first_delivery)

# Для воронки и метрики B нужен только певый заказ в сессии
first_orders = orders.sort_values("created").drop_duplicates("session_id")

# Таблица сессий: одна строка на сессию, в колонках время первого события
session_events = events.dropna(subset=["session_id"])
sessions = session_events.pivot_table(
    index=["session_id", "user_id"], columns="event", values="ts", aggfunc="min"
).reset_index()
sessions = sessions.merge(
    first_orders[["session_id", "delivered"]], on="session_id", how="left"
)

# Воронки. Берем сессии, которые начались не позже 11:00,
# у остальных 2 часа еще не прошли
funnel_window = pd.Timedelta(hours=2)
funnel = sessions[sessions["menu_open"] <= now - funnel_window].copy()
end = funnel["menu_open"] + funnel_window

funnel["cart"] = (funnel["add_to_cart"] >= funnel["menu_open"]) & (funnel["add_to_cart"] <= end)
funnel["order"] = funnel["cart"] & (funnel["order_created"] >= funnel["add_to_cart"]) & (funnel["order_created"] <= end)
funnel["received"] = funnel["order"] & (funnel["delivered"] >= funnel["order_created"]) & (funnel["delivered"] <= end)

steps = ["cart", "order", "received"]
print("Сессий всего:", len(funnel))
print(funnel[steps].sum())

# Человек прошел шаг, если прошел его хотя бы в одной сессии
users = funnel.groupby("user_id")[steps].max()
print("Пользователей всего:", len(users))
print(users.sum())

# Метрика A - Заказ o4 оформлен в 12:15, а срез в 13:00 прошло только 45 минут
# поэтому оставляем заказы не позже 12:00, и o4 не попадает
# ни в числитель, ни в знаменатель, хотя он уже доставлен
window_a = pd.Timedelta(minutes=60)
mature = orders[orders["created"] <= now - window_a]
delivery_time = mature["delivered"] - mature["created"]
on_time = delivery_time <= window_a
print("Метрика A:", on_time.sum(), "из", len(mature))

# Метрика B - Здесь окно 30 минут, поэтому s5 уже можно брать
window_b = pd.Timedelta(minutes=30)
ready = sessions[sessions["menu_open"] <= now - window_b]
time_to_order = ready["order_created"] - ready["menu_open"]
time_to_order = time_to_order[time_to_order <= window_b]
print("Метрика B:", len(time_to_order), "из", len(ready))
print("Медиана:", time_to_order.median())