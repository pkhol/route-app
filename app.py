import math
import streamlit as st
import pandas as pd
import folium
from streamlit_folium import st_folium
from streamlit_gsheets import GSheetsConnection

st.set_page_config(page_title="Маршрут по дням", layout="wide")
st.title("🚗 Суточный маршрут по данным из Google Таблицы")

# ---------- Чтение ----------
@st.cache_data(ttl=600, show_spinner="Читаем Google Таблицу…")
def load_data():
    conn = st.connection("gsheets", type=GSheetsConnection)
    return conn.read(ttl=600)

try:
    df = load_data()
except Exception as e:
    st.error(f"Не удалось прочитать таблицу: {e}")
    st.info("Проверьте: (1) расшарена ли таблица, (2) правильный ли ID в secrets.toml, "
            "(3) есть ли доступ у сервисного аккаунта.")
    st.stop()

if df.empty:
    st.error("Таблица пустая.")
    st.stop()

# ---------- Автоопределение колонок (АДАПТИРОВАНО ПОД ВАШИ ДАННЫЕ) ----------
def find_col(df, candidates):
    for c in df.columns:
        cl = str(c).lower().strip()
        for cand in candidates:
            if cand in cl:
                return c
    return None

with st.sidebar:
    st.header("Колонки")
    all_cols = [""] + list(df.columns)

    # Ищем именно ваши названия
    dt_col     = find_col(df, ["дата", "время", "date", "time"])
    lat_col    = find_col(df, ["координат", "широт", "latitude", "lat"])
    lon_col    = find_col(df, ["долгот", "longitude", "lon", "lng"])
    speed_col  = find_col(df, ["скорост", "speed"])
    status_col = find_col(df, ["тип сообщения", "статус", "двигател", "engine"])
    addr_col   = find_col(df, ["место", "адрес", "address"])

    def idx(c):
        return all_cols.index(c) if c in all_cols else 0

    dt_col     = st.selectbox("Дата/время", all_cols, index=idx(dt_col))
    lat_col    = st.selectbox("Широта (Координаты)", all_cols, index=idx(lat_col))
    lon_col    = st.selectbox("Долгота", all_cols, index=idx(lon_col))
    speed_col  = st.selectbox("Скорость", all_cols, index=idx(speed_col))
    status_col = st.selectbox("Тип сообщения", all_cols, index=idx(status_col))
    addr_col   = st.selectbox("Место расположения", all_cols, index=idx(addr_col))

if not dt_col or not lat_col or not lon_col:
    st.warning("Слева выберите колонки: дата/время, широта, долгота.")
    st.stop()

# ---------- Очистка ----------
def to_num(s):
    return pd.to_numeric(
        s.astype(str).str.replace(",", ".", regex=False).str.replace(" ", "", regex=False),
        errors="coerce"
    )

work = df.copy()
# Формат у вас: 01.01.2024 5:09 (dayfirst=True обязателен)
work["_dt"] = pd.to_datetime(work[dt_col], errors="coerce", dayfirst=True)
work["_lat"] = to_num(work[lat_col])
work["_lon"] = to_num(work[lon_col])
work["_speed"] = to_num(work[speed_col]).fillna(0) if speed_col else 0

work = work.dropna(subset=["_dt", "_lat", "_lon"])
work = work[(work["_lat"].between(-90, 90)) & (work["_lon"].between(-180, 180))]
work = work.sort_values("_dt").reset_index(drop=True)

if work.empty:
    st.error("После очистки не осталось валидных строк.")
    st.stop()

# ---------- Haversine ----------
def haversine(lat1, lon1, lat2, lon2):
    R = 6371000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp/2)**2 + math.cos(p1)*math.cos(p2)*math.sin(dl/2)**2
    return 2 * R * math.asin(math.sqrt(a))

# ---------- Фильтр по дате ----------
min_d = work["_dt"].dt.date.min()
max_d = work["_dt"].dt.date.max()

with st.sidebar:
    st.header("Период")
    picked = st.date_input(
        "День или диапазон",
        value=(min_d, max_d),
        min_value=min_d,
        max_value=max_d,
        format="DD.MM.YYYY",
    )

if isinstance(picked, (tuple, list)) and len(picked) == 2:
    start, end = picked
elif isinstance(picked, (tuple, list)) and len(picked) == 1:
    start = end = picked[0]
else:
    start = end = picked

mask = (work["_dt"].dt.date >= start) & (work["_dt"].dt.date <= end)
day = work[mask].copy().reset_index(drop=True)

if day.empty:
    st.warning("За выбранный период нет данных.")
    st.stop()

# ---------- Площадка ----------
with st.sidebar:
    st.header("🏭 Площадка")
    use_site = st.checkbox("Учитывать площадку", value=False)

    site_name = st.text_input("Название", value="Площадка", disabled=not use_site)

    default_lat = float(day["_lat"].iloc[0])
    default_lon = float(day["_lon"].iloc[0])

    site_lat = st.number_input(
        "Широта площадки", value=default_lat, format="%.6f",
        disabled=not use_site,
    )
    site_lon = st.number_input(
        "Долгота площадки", value=default_lon, format="%.6f",
        disabled=not use_site,
    )
    site_radius = st.number_input(
        "Радиус, м", value=100, min_value=10, max_value=5000, step=10,
        disabled=not use_site,
    )

    only_with_visit = st.checkbox(
        "Только дни с заездом на площадку",
        value=False, disabled=not use_site,
    )

# ---------- Поиск визитов ----------
def find_visits(points_df, clat, clon, radius_m):
    visits = []
    inside = False
    entry_time = None
    inside_count = 0

    for _, r in points_df.iterrows():
        d = haversine(r["_lat"], r["_lon"], clat, clon)
        is_in = d <= radius_m

        if is_in and not inside:
            inside = True
            entry_time = r["_dt"]
            inside_count = 1
        elif is_in and inside:
            inside_count += 1
        elif not is_in and inside:
            inside = False
            visits.append({
                "entry": entry_time,
                "exit": r["_dt"],
                "n_points": inside_count,
                "still_inside": False,
            })
            inside_count = 0

    if inside:
        visits.append({
            "entry": entry_time,
            "exit": points_df["_dt"].iloc[-1],
            "n_points": inside_count,
            "still_inside": True,
        })

    return visits

visits = []
visit_dates = set()
if use_site:
    visits = find_visits(day, site_lat, site_lon, site_radius)
    for v in visits:
        d1 = v["entry"].date()
        d2 = v["exit"].date()
        cur = d1
        while cur <= d2:
            visit_dates.add(cur)
            cur += pd.Timedelta(days=1)

# ---------- Фильтрация ----------
if use_site and only_with_visit and visit_dates:
    day = day[day["_dt"].dt.date.isin(visit_dates)].reset_index(drop=True)
    if day.empty:
        st.warning("Нет точек в дни с заездом на площадку.")
        st.stop()

# ---------- Статистика ----------
dist = 0.0
for i in range(1, len(day)):
    dist += haversine(
        day.loc[i-1, "_lat"], day.loc[i-1, "_lon"],
        day.loc[i,   "_lat"], day.loc[i,   "_lon"],
    )

duration = day["_dt"].iloc[-1] - day["_dt"].iloc[0]

c1, c2, c3, c4 = st.columns(4)
c1.metric("Точек", len(day))
c2.metric("Пробег", f"{dist/1000:.1f} км")
c3.metric("Начало", day["_dt"].iloc[0].strftime("%d.%m %H:%M"))
c4.metric("Конец",  day["_dt"].iloc[-1].strftime("%d.%m %H:%M"))
st.caption(f"Длительность: {str(duration).split('.')[0]}")

# ---------- Таблица визитов ----------
if use_site and visits:
    st.subheader(f"Заезды на площадку «{site_name}»")
    rows = []
    for v in visits:
        dur = v["exit"] - v["entry"]
        rows.append({
            "Заехала": v["entry"].strftime("%d.%m.%Y %H:%M"),
            "Уехала":  v["exit"].strftime("%d.%m.%Y %H:%M"),
            "Длительность": str(dur).split(".")[0],
            "Точек внутри": v["n_points"],
            "Примечание": "оставалась на площадке к концу периода" if v["still_inside"] else "",
        })
    visits_df = pd.DataFrame(rows)
    st.dataframe(visits_df, use_container_width=True)

    st.download_button(
        "⬇️ Скачать заезды в CSV",
        visits_df.to_csv(index=False).encode("utf-8-sig"),
        file_name=f"visits_{site_name}.csv",
        mime="text/csv",
    )
elif use_site:
    st.info("За выбранный период заездов на площадку не найдено.")

# ---------- Карта ----------
def speed_color(v):
    if v < 2:   return "#888888"
    if v < 40:  return "#2ecc71"
    if v < 80:  return "#f39c12"
    return "#e74c3c"

center = [day["_lat"].mean(), day["_lon"].mean()]
m = folium.Map(location=center, zoom_start=12, tiles="OpenStreetMap")

folium.Marker(
    [day.loc[0, "_lat"], day.loc[0, "_lon"]],
    popup=f"Начало: {day.loc[0, '_dt']}",
    icon=folium.Icon(color="green", icon="play"),
).add_to(m)
folium.Marker(
    [day.loc[len(day)-1, "_lat"], day.loc[len(day)-1, "_lon"]],
    popup=f"Конец: {day.loc[len(day)-1, '_dt']}",
    icon=folium.Icon(color="red", icon="stop"),
).add_to(m)

for i in range(1, len(day)):
    p1 = [day.loc[i-1, "_lat"], day.loc[i-1, "_lon"]]
    p2 = [day.loc[i,   "_lat"], day.loc[i,   "_lon"]]
    
    # Красивое всплывающее окно при клике на линию
    parts = [
        f"**{day.loc[i, '_dt']}**",
        f"Скорость: {day.loc[i, '_speed']} км/ч"
    ]
    if status_col:
        parts.append(f"Событие: {day.loc[i, status_col]}")
    if addr_col:
        parts.append(f"Адрес: {day.loc[i, addr_col]}")
        
    folium.PolyLine(
        [p1, p2],
        color=speed_color(day.loc[i, "_speed"]),
        weight=4, opacity=0.85,
        popup="<br>".join(parts),
    ).add_to(m)

if len(day) <= 5000:
    for i in range(len(day)):
        folium.CircleMarker(
            [day.loc[i, "_lat"], day.loc[i, "_lon"]],
            radius=2, color="#333", fill=True, fill_opacity=0.6,
            popup=f"{day.loc[i, '_dt']} | {day.loc[i, '_speed']} км/ч",
        ).add_to(m)

if use_site:
    folium.Circle(
        location=[site_lat, site_lon],
        radius=site_radius,
        color="#1f77b4", fill=True, fill_opacity=0.15, weight=2,
        popup=f"{site_name} ({site_radius} м)",
        tooltip=f"{site_name} — радиус {site_radius} м",
    ).add_to(m)
    folium.Marker(
        [site_lat, site_lon],
        icon=folium.Icon(color="blue", icon="home"),
        popup=site_name,
    ).add_to(m)

if len(day) > 1:
    m.fit_bounds([[day["_lat"].min(), day["_lon"].min()],
                  [day["_lat"].max(), day["_lon"].max()]])

st_folium(m, width=None, height=650, returned_objects=[])

st.markdown("""
**Скорость:** 🟢 до 40 км/ч · 🟠 40–80 км/ч · 🔴 выше 80 км/ч · ⚫ стоит (до 2 км/ч)
""")

with st.expander("Показать данные за период"):
    st.dataframe(day.drop(columns=["_lat", "_lon"]), use_container_width=True)