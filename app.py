# ============================================================================
# מנתח משחקי כדורגל, גרסה 2 (v2.0-elo-dc)
# מודל: דירוג Elo + פואסון עם דעיכת זמן ותיקון Dixon-Coles.
# כל הספים והמסקנות בקובץ זה נמדדו ב-Walk-Forward על משחקי בדיקה (ראה סעיפים 16-18 בתיעוד).
# הגרסה הישנה נשמרת ב-app_v1.py לצורך חזרה אחורה.
# ============================================================================
import json
import math
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import datetime, timedelta

import gspread
import numpy as np
import pandas as pd
import requests
import streamlit as st
from google.oauth2.service_account import Credentials
from scipy.optimize import minimize
from scipy.special import expit, gammaln
from scipy.stats import nbinom

st.set_page_config(page_title="⚽ מנתח משחקי כדורגל v2", page_icon="⚽", layout="wide")
st.markdown("""
<style>
    .stApp { direction: rtl; }
    .stSelectbox { direction: rtl; }
    h1, h2, h3, p { text-align: right; }
</style>
""", unsafe_allow_html=True)

MODEL_VERSION = "v2.0-elo-dc"
API_KEY = st.secrets["API_KEY"]
RAPIDAPI_KEY = st.secrets.get("RAPIDAPI_KEY", "")
HEADERS = {"x-apisports-key": API_KEY}
BASE_URL = "https://v3.football.api-sports.io"

_now = datetime.now()
SEASON = _now.year if _now.month >= 8 else _now.year - 1
HISTORY_SEASONS = list(range(SEASON - 4, SEASON + 1))
TODAY = _now.strftime("%Y-%m-%d")

LEAGUES = {"Premier League": 39, "La Liga": 140, "Bundesliga": 78,
           "Serie A": 135, "Ligue 1": 61, "Eredivisie": 88, "Ligat Ha'al": 383}
LEAGUE_BY_ID = {v: k for k, v in LEAGUES.items()}

# ---- פרמטרים שנבחרו על עונת 2023 בלבד (שלב 3) ----
ELO_K, ELO_HA, ELO_GD, ELO_CARRY = 20, 50, True, 0.85
DC_HALF_LIFE_DAYS, DC_REG = 365, 3.0
GN = 11  # גודל מטריצת התוצאות 11x11

# ---- ספי הרמזור שנמדדו (שלב 5). ירוק / צהוב לפי ביטחון = ההסתברות של ההימור שנבחר ----
TL_OUTCOME = (0.51, 0.40)   # 1X2
TL_OU25 = (0.69, 0.59)      # Over/Under 2.5


# ============================== נתונים ==============================
@st.cache_data(ttl=6 * 3600, show_spinner=False)
def load_history():
    rows, errors = [], []
    for lname, lid in LEAGUES.items():
        for s in HISTORY_SEASONS:
            try:
                r = requests.get(f"{BASE_URL}/fixtures", headers=HEADERS,
                                 params={"league": lid, "season": s, "status": "FT"}, timeout=30)
                data = r.json()
            except Exception as e:
                errors.append(f"{lname} {s}: {e}")
                continue
            if data.get("errors"):
                errors.append(f"{lname} {s}: {data['errors']}")
                continue
            for m in data.get("response", []):
                gh, ga = m["goals"]["home"], m["goals"]["away"]
                if gh is None or ga is None:
                    continue
                rows.append({"fixture_id": m["fixture"]["id"], "ts": int(m["fixture"]["timestamp"]),
                             "date": m["fixture"]["date"][:10], "season": s, "league_id": lid, "league": lname,
                             "home_id": m["teams"]["home"]["id"], "home": m["teams"]["home"]["name"],
                             "away_id": m["teams"]["away"]["id"], "away": m["teams"]["away"]["name"],
                             "gh": int(gh), "ga": int(ga)})
    cols = ["fixture_id", "ts", "date", "season", "league_id", "league", "home_id", "home",
            "away_id", "away", "gh", "ga"]
    df = pd.DataFrame(rows, columns=cols)
    if not df.empty:
        df = df.sort_values(["ts", "fixture_id"]).reset_index(drop=True)
    return df, errors


# ============================== Elo ==============================
def elo_run(df):
    """עובר על כל המשחקים לפי סדר זמן. מחזיר דירוגים נוכחיים והפרש הדירוג לפני כל משחק."""
    rat = defaultdict(dict)
    cur = {}
    d = np.zeros(len(df))

    def ensure_season(l, s):
        if cur.get(l) != s:
            if rat[l]:
                m = np.mean(list(rat[l].values()))
                for t in rat[l]:
                    rat[l][t] = m + ELO_CARRY * (rat[l][t] - m)
            cur[l] = s

    L, S, Hh, Aa = df["league_id"].values, df["season"].values, df["home_id"].values, df["away_id"].values
    GHh, GAa = df["gh"].values, df["ga"].values
    for j in range(len(df)):
        l = L[j]
        ensure_season(l, S[j])
        rh = rat[l].setdefault(Hh[j], 1500.0)
        ra = rat[l].setdefault(Aa[j], 1500.0)
        d[j] = rh - ra
        exp = 1.0 / (1.0 + 10 ** (-((rh - ra) + ELO_HA) / 400.0))
        s = 1.0 if GHh[j] > GAa[j] else 0.5 if GHh[j] == GAa[j] else 0.0
        g = (1.0 + math.log(1 + abs(GHh[j] - GAa[j]))) if ELO_GD else 1.0
        delta = ELO_K * g * (s - exp)
        rat[l][Hh[j]] = rh + delta
        rat[l][Aa[j]] = ra - delta
    for l in list(rat.keys()):
        ensure_season(l, SEASON)
    return rat, d


def ordlogit_fit(d, y):
    x = d / 100.0

    def nll(th):
        b, c1, dl = th
        c2 = c1 + np.exp(dl)
        pA = expit(c1 - b * x)
        pAD = expit(c2 - b * x)
        pD = np.clip(pAD - pA, 1e-9, 1)
        pA = np.clip(pA, 1e-9, 1)
        pH = np.clip(1 - pAD, 1e-9, 1)
        return -np.log(np.where(y == 0, pH, np.where(y == 1, pD, pA))).sum()

    return minimize(nll, [0.8, -0.9, 0.2], method="BFGS").x


def ordlogit_probs(th, d):
    b, c1, dl = th
    c2 = c1 + np.exp(dl)
    x = d / 100.0
    pA = expit(c1 - b * x)
    pAD = expit(c2 - b * x)
    return np.array([1 - pAD, pAD - pA, pA])


@st.cache_data(ttl=6 * 3600, show_spinner=False)
def build_elo(df):
    rat, d = elo_run(df)
    y = np.where(df["gh"].values > df["ga"].values, 0, np.where(df["gh"].values == df["ga"].values, 1, 2))
    use = df["season"].values >= SEASON - 3  # הראשונות משמשות לחימום הדירוג
    th = ordlogit_fit(d[use], y[use])
    return {k: dict(v) for k, v in rat.items()}, th


# ============================== פואסון + Dixon-Coles ==============================
KK = np.arange(GN)
SUMIDX = np.add.outer(KK, KK).ravel()


def fit_poisson(dl, t_ref):
    teams = np.unique(np.concatenate([dl["home_id"].values, dl["away_id"].values]))
    tmap = {t: k for k, t in enumerate(teams)}
    nT = len(teams)
    hi = np.fromiter((tmap[t] for t in dl["home_id"].values), int, len(dl))
    ai = np.fromiter((tmap[t] for t in dl["away_id"].values), int, len(dl))
    gh = dl["gh"].values.astype(float)
    ga = dl["ga"].values.astype(float)
    w = np.exp(-math.log(2) * ((t_ref - dl["ts"].values) / 86400.0) / DC_HALF_LIFE_DAYS)
    reg = DC_REG

    def f(th):
        c, hadv = th[0], th[1]
        att, dfn = th[2:2 + nT], th[2 + nT:]
        lh = c + hadv + att[hi] - dfn[ai]
        la = c + att[ai] - dfn[hi]
        mh, ma = np.exp(lh), np.exp(la)
        nll = (w * (mh - gh * lh + ma - ga * la)).sum() + 0.5 * reg * ((att ** 2).sum() + (dfn ** 2).sum())
        rh, ra = w * (mh - gh), w * (ma - ga)
        g = np.zeros_like(th)
        g[0] = rh.sum() + ra.sum()
        g[1] = rh.sum()
        g[2:2 + nT] = np.bincount(hi, rh, nT) + np.bincount(ai, ra, nT) + reg * att
        g[2 + nT:] = -(np.bincount(ai, rh, nT) + np.bincount(hi, ra, nT)) + reg * dfn
        return nll, g

    th0 = np.zeros(2 + 2 * nT)
    th0[0] = math.log(max(0.5, (gh.mean() + ga.mean()) / 2))
    r = minimize(f, th0, jac=True, method="L-BFGS-B")
    c, hadv = r.x[0], r.x[1]
    att, dfn = r.x[2:2 + nT], r.x[2 + nT:]
    mh = np.exp(c + hadv + att[hi] - dfn[ai])
    ma = np.exp(c + att[ai] - dfn[hi])
    low = (gh <= 1) & (ga <= 1)
    x, y, m1, m2, wl = gh[low], ga[low], mh[low], ma[low], w[low]
    best_rho, best_ll = 0.0, -1e18
    for rho in np.linspace(-0.25, 0.15, 41):
        tau = np.where((x == 0) & (y == 0), 1 - m1 * m2 * rho,
              np.where((x == 0) & (y == 1), 1 + m1 * rho,
              np.where((x == 1) & (y == 0), 1 + m2 * rho, 1 - rho)))
        if (tau <= 0).any():
            continue
        ll = (wl * np.log(tau)).sum()
        if ll > best_ll:
            best_rho, best_ll = rho, ll
    return {"tmap": tmap, "att": att, "def": dfn, "c": c, "hadv": hadv, "rho": best_rho}


def score_matrix(mh, ma, rho):
    px = np.exp(-mh + KK * np.log(mh) - gammaln(KK + 1))
    py = np.exp(-ma + KK * np.log(ma) - gammaln(KK + 1))
    M = np.outer(px, py)
    M[0, 0] *= max(1e-9, 1 - mh * ma * rho)
    M[0, 1] *= max(1e-9, 1 + mh * rho)
    M[1, 0] *= max(1e-9, 1 + ma * rho)
    M[1, 1] *= max(1e-9, 1 - rho)
    return M / M.sum()


@st.cache_data(ttl=6 * 3600, show_spinner=False)
def fit_league_model(df, league_id):
    dl = df[(df["league_id"] == league_id) & (df["season"] >= SEASON - 3)]
    if len(dl) < 60:
        return None
    return fit_poisson(dl, float(df["ts"].max()) + 3600)


def games_count(df, league_id, team_id, since_days=730):
    lim = df["ts"].max() - since_days * 86400
    d = df[(df["league_id"] == league_id) & (df["ts"] >= lim)]
    return int(((d["home_id"] == team_id) | (d["away_id"] == team_id)).sum())


def predict_match(df, league_id, home_id, away_id):
    m = fit_league_model(df, league_id)
    if m is None:
        return None
    ki, kj = m["tmap"].get(home_id), m["tmap"].get(away_id)
    ah = m["att"][ki] if ki is not None else 0.0
    dh = m["def"][ki] if ki is not None else 0.0
    aa = m["att"][kj] if kj is not None else 0.0
    da = m["def"][kj] if kj is not None else 0.0
    mh = math.exp(m["c"] + m["hadv"] + ah - da)
    ma = math.exp(m["c"] + aa - dh)
    M = score_matrix(mh, ma, m["rho"])
    pt = np.bincount(SUMIDX, weights=M.ravel(), minlength=2 * GN - 1)
    flat = np.argsort(-M.ravel())[:5]
    top5 = [(int(i // GN), int(i % GN), float(M.ravel()[i])) for i in flat]
    out = {"mu_h": mh, "mu_a": ma, "rho": m["rho"],
           "pH": float(np.tril(M, -1).sum()), "pD": float(np.trace(M)), "pA": float(np.triu(M, 1).sum()),
           "pO15": float(pt[2:].sum()), "pO25": float(pt[3:].sum()), "pO35": float(pt[4:].sum()),
           "pBTTS": float(M[1:, 1:].sum()), "exp_total": mh + ma,
           "p01": float(pt[:2].sum()), "p23": float(pt[2:4].sum()), "p4": float(pt[4:].sum()),
           "top5": top5, "known_home": ki is not None, "known_away": kj is not None}
    return out


def elo_predict(rat, th, league_id, home_id, away_id):
    r = rat.get(league_id, {})
    d = r.get(home_id, 1500.0) - r.get(away_id, 1500.0)
    p = ordlogit_probs(th, np.array([d]))
    return d, [float(x) for x in p.ravel()]


# ============================== קרנות: התפלגות ליגתית ==============================
@st.cache_data(ttl=24 * 3600, show_spinner=False)
def league_corner_totals(ids):
    totals = []
    ids = list(ids)
    for k in range(0, len(ids), 20):
        chunk = ids[k:k + 20]
        try:
            r = requests.get(f"{BASE_URL}/fixtures", headers=HEADERS,
                             params={"ids": "-".join(str(i) for i in chunk)}, timeout=40)
            data = r.json()
        except Exception:
            continue
        for it in data.get("response", []) or []:
            vals = []
            for ts_ in it.get("statistics") or []:
                for st_ in ts_.get("statistics") or []:
                    if st_.get("type") == "Corner Kicks" and st_.get("value") is not None:
                        try:
                            vals.append(int(st_["value"]))
                        except Exception:
                            pass
            if len(vals) == 2:
                totals.append(sum(vals))
    return totals


def corner_distribution(totals):
    if len(totals) < 40:
        return None
    mu = float(np.mean(totals))
    var = float(np.var(totals))
    al = max(1e-4, (var - mu) / mu ** 2)
    n = 1.0 / al
    cdf = lambda k: float(nbinom.cdf(k, n, n / (n + mu)))
    return {"mu": mu, "alpha": al, "n": len(totals),
            "pO85": 1 - cdf(8), "pO95": 1 - cdf(9), "pO105": 1 - cdf(10), "pO115": 1 - cdf(11)}


# ============================== רמזור ==============================
def light(conf, thresholds):
    g, y = thresholds
    return "🟢" if conf >= g else "🟡" if conf >= y else "🔴"


# ============================== מידע נוסף (לא נכנס לחישוב) ==============================
@st.cache_data(ttl=3600, show_spinner=False)
def get_injuries(team_id, league_id):
    try:
        data = requests.get(f"{BASE_URL}/injuries", headers=HEADERS,
                            params={"team": team_id, "league": league_id, "season": SEASON}, timeout=20).json()
    except Exception:
        return []
    if data.get("errors") or not data.get("response"):
        return []
    srt = sorted(data["response"], key=lambda x: x["fixture"]["date"], reverse=True)
    last = srt[0]["fixture"]["date"][:10]
    seen, out = set(), []
    for rec in srt:
        if rec["fixture"]["date"][:10] != last:
            break
        if rec["team"]["id"] != team_id or rec["player"]["id"] in seen:
            continue
        seen.add(rec["player"]["id"])
        out.append({"שם": rec["player"]["name"], "סיבה": rec["player"]["reason"]})
    return out


@st.cache_data(ttl=600, show_spinner=False)
def get_news(team):
    try:
        url = f"https://news.google.com/rss/search?q={team}+football&hl=en&gl=US&ceid=US:en"
        root = ET.fromstring(requests.get(url, timeout=5).content)
        return [it.find("title").text for it in root.findall(".//item")[:3]]
    except Exception:
        return []


def get_second_opinion(home, away):
    if not RAPIDAPI_KEY:
        return None
    try:
        r = requests.get("https://football-prediction-api.p.rapidapi.com/api/v2/predictions",
                         params={"market": "classic", "iso_date": TODAY, "federation": "UEFA"},
                         headers={"X-RapidAPI-Key": RAPIDAPI_KEY,
                                  "X-RapidAPI-Host": "football-prediction-api.p.rapidapi.com"}, timeout=20)
        data = r.json()
    except Exception:
        return None
    if isinstance(data, dict) and data.get("error"):
        return None
    preds = data.get("data", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
    nm = lambda s: s.lower().strip()
    h, a = nm(home), nm(away)
    for p in preds:
        ph, pa = nm(p.get("home_team", "")), nm(p.get("away_team", ""))
        ok_h = h in ph or ph in h or any(w in ph for w in h.split() if len(w) > 3)
        ok_a = a in pa or pa in a or any(w in pa for w in a.split() if len(w) > 3)
        if ok_h and ok_a:
            return {"pred": p.get("prediction", ""), "odds": p.get("odds", {})}
    return None


# ============================== תיעוד ל-Google Sheets ==============================
SHEET_ID = "1n2yRVm8aw8b_rliXOJ0COqd2v1fjkDeFePOj-oSsl7M"
LOG_TAB = "לוג_v2"
LOG_COLS = ["תאריך ניתוח", "ליגה", "בית", "חוץ", "גרסת מודל",
            "pH", "pD", "pA", "תוצאה מובילה", "ביטחון תוצאה", "רמזור תוצאה",
            "pOver1.5", "pOver2.5", "pOver3.5", "pBTTS", "שערים צפויים", "רמזור O/U 2.5",
            "קרנות pOver9.5", "קרנות צפויות", "משחקי בסיס בית", "משחקי בסיס חוץ",
            "Elo pH", "Elo pD", "Elo pA",
            "תוצאה בפועל", "שערי בית בפועל", "שערי חוץ בפועל", "פגיעה תוצאה", "פגיעה O/U 2.5"]
ACTUAL_FIRST = LOG_COLS.index("תוצאה בפועל")  # אינדקס 24


@st.cache_resource
def connect_log():
    info = json.loads(st.secrets["GCP_JSON"])
    creds = Credentials.from_service_account_info(info, scopes=["https://www.googleapis.com/auth/spreadsheets"])
    sh = gspread.authorize(creds).open_by_key(SHEET_ID)
    try:
        ws = sh.worksheet(LOG_TAB)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=LOG_TAB, rows=3000, cols=len(LOG_COLS))
        ws.append_row(LOG_COLS)
    return ws


def _clean(x):
    if x is None:
        return ""
    if hasattr(x, "item"):
        return x.item()
    if isinstance(x, float):
        return round(x, 4)
    return x


def log_prediction(row):
    if "GCP_JSON" not in st.secrets:
        return False, "התיעוד ל-Sheets לא מוגדר (חסר GCP_JSON ב-Secrets)"
    try:
        ws = connect_log()
        row = [_clean(x) for x in row]
        existing = ws.get_all_values()
        key = [str(x) for x in row[:5]]
        if any(r[:5] == key for r in existing[1:]):
            return True, "התחזית כבר מתועדת היום (לא נוספה שורה כפולה)"
        ws.append_row(row, value_input_option="USER_ENTERED")
        return True, "התחזית תועדה ב-Google Sheets ✅"
    except Exception as e:
        return False, f"שגיאה בתיעוד ל-Sheets: {e}"


def fill_actuals(df):
    """ממלא תוצאות בפועל לשורות לוג ישנות שהמשחק שלהן הסתיים. מחזיר כמה שורות עודכנו."""
    ws = connect_log()
    vals = ws.get_all_values()
    updates, n = [], 0
    for i, r in enumerate(vals[1:], start=2):
        r = r + [""] * (len(LOG_COLS) - len(r))
        if r[ACTUAL_FIRST] != "":
            continue
        cand = df[(df["home"] == r[2]) & (df["away"] == r[3]) & (df["date"] >= r[0])]
        if cand.empty:
            continue
        g = cand.iloc[0]
        res = "בית" if g["gh"] > g["ga"] else "תיקו" if g["gh"] == g["ga"] else "חוץ"
        top = r[8]
        hit1 = int(top == res)
        over = g["gh"] + g["ga"] >= 3
        try:
            hit2 = int((float(r[12]) >= 0.5) == over)
        except ValueError:
            hit2 = ""
        updates.append({"range": f"{gspread.utils.rowcol_to_a1(i, ACTUAL_FIRST + 1)}:{gspread.utils.rowcol_to_a1(i, len(LOG_COLS))}",
                        "values": [[res, int(g["gh"]), int(g["ga"]), hit1, hit2]]})
        n += 1
    if updates:
        ws.batch_update(updates, value_input_option="USER_ENTERED")
    return n


def wilson(h, n, z=1.96):
    if n == 0:
        return (float("nan"), float("nan"))
    p = h / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    w = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return c - w, c + w


# ============================== ממשק ==============================
st.title("⚽ מנתח משחקי כדורגל (גרסה 2)")
st.caption(f"מודל {MODEL_VERSION}: Elo + פואסון עם דעיכת זמן ותיקון Dixon-Coles. עונה {SEASON}.")

with st.spinner("טוען היסטוריית משחקים (עד כמה דקות בהרצה ראשונה)..."):
    df, api_errors = load_history()

if df.empty:
    st.error("לא התקבלו משחקים מה-API.")
    for e in api_errors:
        st.code(e)
    st.info("בדוק את המנוי ב-API-Football ואת המפתח ב-Secrets.")
    if st.button("🔄 נקה מטמון ונסה שוב"):
        st.cache_data.clear()
        st.rerun()
    st.stop()
if api_errors:
    with st.expander(f"⚠️ שגיאות חלקיות מה-API ({len(api_errors)})"):
        for e in api_errors:
            st.code(e)

with st.spinner("מחשב דירוגי Elo..."):
    elo_rat, elo_th = build_elo(df)

tab1, tab2, tab3 = st.tabs(["🔍 ניתוח משחק", "📊 ביצועי המודל במעקב", "ℹ️ איך המודל עובד"])

with tab1:
    cur = df[df["season"] == SEASON]
    teams_by_league = {}
    for lname, lid in LEAGUES.items():
        base = cur if (cur["league_id"] == lid).any() else df[df["season"] == SEASON - 1]
        d = base[base["league_id"] == lid]
        names = sorted(set(d["home"]) | set(d["away"]))
        if names:
            teams_by_league[lname] = names
    name_to_id = {}
    for _, r in df.iterrows():
        name_to_id[(r["league_id"], r["home"])] = r["home_id"]
        name_to_id[(r["league_id"], r["away"])] = r["away_id"]

    c1, c2, c3 = st.columns(3)
    with c1:
        league = st.selectbox("ליגה", list(teams_by_league.keys()))
    with c2:
        home = st.selectbox("קבוצת בית", teams_by_league[league])
    with c3:
        away = st.selectbox("קבוצת חוץ", [t for t in teams_by_league[league] if t != home])

    if st.button("🔍 נתח משחק", type="primary", use_container_width=True):
        lid = LEAGUES[league]
        hid, aid = name_to_id.get((lid, home)), name_to_id.get((lid, away))
        with st.spinner("מחשב..."):
            pred = predict_match(df, lid, hid, aid)
            if pred is None:
                st.error("אין מספיק משחקים בליגה כדי לחשב.")
                st.stop()
            elo_d, elo_p = elo_predict(elo_rat, elo_th, lid, hid, aid)
            n_h, n_a = games_count(df, lid, hid), games_count(df, lid, aid)
            ids = tuple(int(x) for x in df[(df["league_id"] == lid)].tail(160)["fixture_id"].tolist())
            corners = corner_distribution(league_corner_totals(ids))
            inj_h, inj_a = get_injuries(hid, lid), get_injuries(aid, lid)
            news_h, news_a = get_news(home), get_news(away)
            second = get_second_opinion(home, away)

        probs = [pred["pH"], pred["pD"], pred["pA"]]
        labels = [f"ניצחון {home}", "תיקו", f"ניצחון {away}"]
        top = int(np.argmax(probs))
        conf = probs[top]
        tl_out = light(conf, TL_OUTCOME)
        ou_pick_over = pred["pO25"] >= 0.5
        ou_conf = max(pred["pO25"], 1 - pred["pO25"])
        tl_ou = light(ou_conf, TL_OU25)

        st.markdown("---")
        st.subheader(f"🏟️ {home} נגד {away} | {league}")
        warn = []
        if not pred["known_home"] or n_h < 10:
            warn.append(f"{home}: מעט משחקים בבסיס ({n_h} ב-24 החודשים האחרונים). התחזית פחות אמינה.")
        if not pred["known_away"] or n_a < 10:
            warn.append(f"{away}: מעט משחקים בבסיס ({n_a} ב-24 החודשים האחרונים). התחזית פחות אמינה.")
        for w in warn:
            st.warning(w)

        st.markdown("### 🎯 תוצאת המשחק")
        m1, m2, m3 = st.columns(3)
        m1.metric(f"ניצחון {home}", f"{pred['pH'] * 100:.0f}%")
        m2.metric("תיקו", f"{pred['pD'] * 100:.0f}%")
        m3.metric(f"ניצחון {away}", f"{pred['pA'] * 100:.0f}%")
        st.info(f"{tl_out} הימור מוביל: **{labels[top]}** בהסתברות {conf * 100:.0f}%")
        st.caption("רמזור התוצאה נמדד על 5,589 משחקי בדיקה: 🟢 (51%+) פגע בכ-63%, 🟡 (40%-51%) בכ-45%, 🔴 מתחת ל-40% בכ-37%. "
                   "תיקו כמעט אף פעם לא ההסתברות הגבוהה ביותר, ולכן מוצגת ההסתברות עצמה.")
        elo_top = int(np.argmax(elo_p))
        agree = "מסכים" if elo_top == top else "חלוק"
        st.caption(f"בדיקה משלימה, מודל Elo: בית {elo_p[0] * 100:.0f}% | תיקו {elo_p[1] * 100:.0f}% | חוץ {elo_p[2] * 100:.0f}% "
                   f"(הפרש דירוג {elo_d:+.0f}). Elo {agree} עם המודל הראשי.")

        st.markdown("### ⚽ שערים")
        g1, g2, g3, g4 = st.columns(4)
        g1.metric("סה\"כ שערים צפוי", f"{pred['exp_total']:.2f}")
        g2.metric("Over 1.5", f"{pred['pO15'] * 100:.0f}%")
        g3.metric("Over 3.5", f"{pred['pO35'] * 100:.0f}%")
        g4.metric("שתיהן מבקיעות", f"{pred['pBTTS'] * 100:.0f}%")
        side = "Over 2.5" if ou_pick_over else "Under 2.5"
        st.info(f"{tl_ou} Over/Under 2.5: **{side}** בהסתברות {ou_conf * 100:.0f}% (Over 2.5 = {pred['pO25'] * 100:.0f}%)")
        st.caption("רמזור Over/Under 2.5 נמדד: 🟢 (69%+) פגע בכ-67%-70%, 🟡 (59%-69%) בכ-58%-62%, 🔴 בכ-53%-58%. "
                   "לקווי 1.5, 3.5 ולשתיהן מבקיעות אין רמזור, כי המודל לא עבר שם באופן יציב את ההימור הנאיבי. מוצגת הסתברות בלבד.")
        st.caption(f"התפלגות סה\"כ שערים: 0-1: {pred['p01'] * 100:.0f}% | 2-3: {pred['p23'] * 100:.0f}% | 4+: {pred['p4'] * 100:.0f}%")
        st.caption("תוצאות מדויקות הכי סבירות: " + " | ".join(f"{a}-{b} ({p * 100:.0f}%)" for a, b, p in pred["top5"]))

        st.markdown("### 🚩 קרנות")
        if corners:
            k1, k2, k3, k4, k5 = st.columns(5)
            k1.metric("ממוצע ליגה", f"{corners['mu']:.1f}")
            k2.metric("Over 8.5", f"{corners['pO85'] * 100:.0f}%")
            k3.metric("Over 9.5", f"{corners['pO95'] * 100:.0f}%")
            k4.metric("Over 10.5", f"{corners['pO105'] * 100:.0f}%")
            k5.metric("Over 11.5", f"{corners['pO115'] * 100:.0f}%")
            st.caption(f"התפלגות בינומית שלילית על {corners['n']} משחקים אחרונים בליגה. זו התפלגות ליגתית ולא תחזית למשחק הזה. "
                       "מודל לפי קבוצה לא ניצח את ממוצע הליגה בבדיקות, ולכן אין רמזור קרנות בגרסה זו.")
        else:
            st.warning("אין מספיק נתוני קרנות בליגה זו.")

        st.markdown("### ℹ️ מידע נוסף (לא נכנס לחישוב)")
        ca, cb = st.columns(2)
        for col, nm, inj, news in ((ca, home, inj_h, news_h), (cb, away, inj_a, news_a)):
            with col:
                if inj:
                    with st.expander(f"🏥 פציעות והשעיות {nm} ({len(inj)})"):
                        for x in inj:
                            st.write(f"❌ {x['שם']} | {x['סיבה']}")
                if news:
                    with st.expander(f"📰 חדשות {nm}"):
                        for x in news:
                            st.write(f"• {x[:100]}")
        if second:
            st.caption(f"🔮 דעה שנייה (שירות חיצוני, לא נבדק): {second['pred']} | יחסים: {second['odds']}")
        st.caption("פציעות והשעיות לא נבדקו בנתונים היסטוריים, ולכן הן מוצגות כמידע בלבד.")

        row = [TODAY, league, home, away, MODEL_VERSION,
               pred["pH"], pred["pD"], pred["pA"], ["בית", "תיקו", "חוץ"][top], conf, tl_out,
               pred["pO15"], pred["pO25"], pred["pO35"], pred["pBTTS"], pred["exp_total"], tl_ou,
               corners["pO95"] if corners else "", corners["mu"] if corners else "", n_h, n_a,
               elo_p[0], elo_p[1], elo_p[2], "", "", "", "", ""]
        ok, msg = log_prediction(row)
        if ok:
            st.caption(msg)
        else:
            st.warning(msg)

with tab2:
    st.subheader("ביצועי המודל לפי התחזיות שתועדו")
    st.caption("הטבלה נבנית מהלוג ב-Google Sheets (לשונית לוג_v2). כל מספר כאן מבוסס על תחזיות שנשמרו לפני המשחק.")
    if "GCP_JSON" not in st.secrets:
        st.warning("התיעוד ל-Sheets לא מוגדר (חסר GCP_JSON ב-Secrets).")
    else:
        if st.button("🔄 עדכן תוצאות בפועל והצג"):
            try:
                n = fill_actuals(df)
                st.success(f"עודכנו {n} שורות.")
            except Exception as e:
                st.error(f"שגיאה בעדכון: {e}")
        try:
            vals = connect_log().get_all_values()
        except Exception as e:
            vals = []
            st.error(f"שגיאה בקריאת הלוג: {e}")
        if len(vals) > 1:
            log = pd.DataFrame([r + [""] * (len(LOG_COLS) - len(r)) for r in vals[1:]], columns=LOG_COLS)
            st.write(f"סה\"כ תחזיות בלוג: {len(log)} | עם תוצאה בפועל: {(log['תוצאה בפועל'] != '').sum()}")
            done = log[log["תוצאה בפועל"] != ""].copy()
            if len(done) == 0:
                st.info("עדיין אין משחקים שהסתיימו. לחץ על עדכון אחרי שהמשחקים יסתיימו.")
            else:
                done["פגיעה תוצאה"] = pd.to_numeric(done["פגיעה תוצאה"], errors="coerce")
                done["פגיעה O/U 2.5"] = pd.to_numeric(done["פגיעה O/U 2.5"], errors="coerce")
                rows = []
                for nm, col, tl in (("תוצאה 1X2", "פגיעה תוצאה", "רמזור תוצאה"), ("Over/Under 2.5", "פגיעה O/U 2.5", "רמזור O/U 2.5")):
                    for color in ("🟢", "🟡", "🔴", "הכל"):
                        s = done if color == "הכל" else done[done[tl] == color]
                        s = s.dropna(subset=[col])
                        n = len(s)
                        if n == 0:
                            continue
                        h = int(s[col].sum())
                        lo, hi = wilson(h, n)
                        rows.append({"שוק": nm, "רמזור": color, "n": n, "פגיעה %": round(100 * h / n, 1),
                                     "CI95 %": f"[{lo * 100:.0f}, {hi * 100:.0f}]"})
                st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
                st.caption("מה לצפות לפי הבדיקות: תוצאה 🟢 כ-63%, 🟡 כ-45%, 🔴 כ-37%. Over/Under 2.5 🟢 כ-67%-70%, 🟡 כ-58%-62%. "
                           "עם פחות ממאה משחקים בכל צבע, הטעות האפשרית גדולה (5 עד 10 נקודות).")

with tab3:
    st.subheader("איך המודל עובד")
    st.markdown("""
**המודל הראשי:** פואסון עם התקפה והגנה לכל קבוצה, דעיכת זמן (מחצית חיים 365 יום), כיווץ לממוצע הליגה ותיקון Dixon-Coles לתוצאות נמוכות. 
ממטריצת התוצאות המשותפת נגזרים כל השווקים: תוצאה, Over/Under, שתיהן מבקיעות ותוצאות מדויקות. מודל Elo (K=20, יתרון בית 50, שימור 0.85 בין עונות) משמש כבדיקה משלימה.

**מה נבדק (Walk-Forward, 5,589 משחקי בדיקה, עונות 2024 ואילך):**

| מודל | Log Loss | דיוק תוצאה |
|---|---|---|
| תמיד ניצחון בית | 1.0747 | 43.0% |
| המודל הישן של האפליקציה | לא נמדד | 41.7% |
| Elo | 0.9940 | 52.0% |
| **פואסון + Dixon-Coles (הנוכחי)** | **0.9909** | **52.1%** |

**מה נבדק ולא שיפר:** מומנטום (חלונות שונים), ראש בראש, מוטיבציה לפי טבלה, מנוחה ועומס, מאמן חדש, חסרים מההרכב ויתרון ביתיות פרטני. 
בעיטות למסגרת, xG והחזקה הראו כיוון חיובי אבל לא אושרו בבדיקה על עונה נפרדת, ולכן אינם במודל.

**מגבלות:** אחוזי פגיעה אינם רווח, והמודל לא הושווה ליחסי הימורים. פציעות לא נבדקו בנתונים היסטוריים. 
בשווקי שערים השיפור צנוע. גרסה קודמת נשמרת בקובץ app_v1.py.
""")
