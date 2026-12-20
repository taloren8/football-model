import streamlit as st
import requests
import pandas as pd
from datetime import datetime, timedelta
import xml.etree.ElementTree as ET
import statistics
import math
import json
import gspread
from google.oauth2.service_account import Credentials

st.set_page_config(
    page_title="⚽ מנתח משחקי כדורגל",
    page_icon="⚽",
    layout="wide"
)

st.markdown("""
<style>
    .stApp { direction: rtl; }
    .stSelectbox { direction: rtl; }
    h1, h2, h3, p { text-align: right; }
</style>
""", unsafe_allow_html=True)

API_KEY = st.secrets["API_KEY"]
RAPIDAPI_KEY = st.secrets["RAPIDAPI_KEY"]
HEADERS = {"x-apisports-key": API_KEY}

# עונה דינמית: משחקים מתחילים באוגוסט, לכן מאוגוסט ואילך העונה היא השנה הנוכחית
_עכשיו = datetime.now()
SEASON = _עכשיו.year if _עכשיו.month >= 8 else _עכשיו.year - 1

LEAGUES = {
    "Premier League": 39, "La Liga": 140, "Bundesliga": 78,
    "Serie A": 135, "Ligue 1": 61, "Eredivisie": 88, "Ligat Ha'al": 383
}

ערים = {
    "Premier League": "London", "La Liga": "Madrid", "Bundesliga": "Munich",
    "Serie A": "Milan", "Ligue 1": "Paris", "Eredivisie": "Amsterdam", "Ligat Ha'al": "Tel Aviv"
}

היום = datetime.now().strftime("%Y-%m-%d")
לפני_חודשיים = (datetime.now() - timedelta(days=60)).strftime("%Y-%m-%d")

@st.cache_data(ttl=3600)
def טען_נתונים():
    all_matches = []
    שגיאות = []
    for league_name, league_id in LEAGUES.items():
        url = "https://v3.football.api-sports.io/fixtures"
        params = {"league": league_id, "season": SEASON, "from": לפני_חודשיים, "to": היום, "status": "FT"}
        try:
            response = requests.get(url, headers=HEADERS, params=params, timeout=20)
            data = response.json()
        except Exception as e:
            שגיאות.append(f"{league_name}: {e}")
            continue
        if data.get("errors"):
            שגיאות.append(f"{league_name}: {data['errors']}")
            continue
        for match in data.get("response", []):
            all_matches.append({
                "ליגה": league_name,
                "תאריך": match["fixture"]["date"][:10],
                "בית": match["teams"]["home"]["name"],
                "חוץ": match["teams"]["away"]["name"],
                "בית_id": match["teams"]["home"]["id"],
                "חוץ_id": match["teams"]["away"]["id"],
                "שערי בית": match["goals"]["home"],
                "שערי חוץ": match["goals"]["away"],
                "תוצאה": "בית" if match["teams"]["home"]["winner"] else
                          "חוץ" if match["teams"]["away"]["winner"] else "תיקו"
            })
    עמודות = ["ליגה", "תאריך", "בית", "חוץ", "בית_id", "חוץ_id", "שערי בית", "שערי חוץ", "תוצאה"]
    return pd.DataFrame(all_matches, columns=עמודות), שגיאות

@st.cache_data(ttl=3600)
def קבל_מצב_טבלה(league_id):
    url = "https://v3.football.api-sports.io/standings"
    params = {"league": league_id, "season": SEASON}
    response = requests.get(url, headers=HEADERS, params=params)
    data = response.json()
    if not data.get("response"): return {}
    טבלה = {}
    standings = data["response"][0]["league"]["standings"][0]
    סה_כ = len(standings)
    for קבוצה in standings:
        שם = קבוצה["team"]["name"]
        מקום = קבוצה["rank"]
        נקודות = קבוצה["points"]
        אחוז = מקום / סה_כ
        if מקום <= 3: אזור, בונוס = "מירוץ אליפות 🏆", 5
        elif מקום <= 6: אזור, בונוס = "אזור אירופה 🌍", 6
        elif אחוז >= 0.85: אזור, בונוס = "אזור הורדה 🔴", 10
        elif אחוז >= 0.75: אזור, בונוס = "אזור פלייאוף ⚠️", 8
        else: אזור, בונוס = "אמצע טבלה ➖", -5
        טבלה[שם] = {"מקום": מקום, "נקודות": נקודות, "אזור": אזור, "בונוס": בונוס}
    return טבלה

def חשב_ציון_טבלה(קבוצה, ליגה, טבלאות):
    if ליגה not in טבלאות or קבוצה not in טבלאות[ליגה]: return 0, "לא ידוע"
    נ = טבלאות[ליגה][קבוצה]
    return נ["בונוס"], f"מקום {נ['מקום']} | {נ['נקודות']} נק' | {נ['אזור']}"

def חשב_מומנטום(קבוצה, df, num_matches=5):
    df_ליגה = df[df["ליגה"].isin(list(LEAGUES.keys()))].copy()
    בית = df_ליגה[df_ליגה["בית"] == קבוצה].copy()
    בית["תוצאה_קבוצה"] = בית["תוצאה"].map({"בית":"ניצחון","תיקו":"תיקו","חוץ":"הפסד"})
    חוץ = df_ליגה[df_ליגה["חוץ"] == קבוצה].copy()
    חוץ["תוצאה_קבוצה"] = חוץ["תוצאה"].map({"חוץ":"ניצחון","תיקו":"תיקו","בית":"הפסד"})
    כל_משחקים = pd.concat([בית[["תאריך","תוצאה_קבוצה"]], חוץ[["תאריך","תוצאה_קבוצה"]]]).sort_values("תאריך").tail(num_matches)
    if len(כל_משחקים) < 3:
        בית2 = df[df["בית"] == קבוצה].copy()
        בית2["תוצאה_קבוצה"] = בית2["תוצאה"].map({"בית":"ניצחון","תיקו":"תיקו","חוץ":"הפסד"})
        חוץ2 = df[df["חוץ"] == קבוצה].copy()
        חוץ2["תוצאה_קבוצה"] = חוץ2["תוצאה"].map({"חוץ":"ניצחון","תיקו":"תיקו","בית":"הפסד"})
        כל_משחקים = pd.concat([בית2[["תאריך","תוצאה_קבוצה"]], חוץ2[["תאריך","תוצאה_קבוצה"]]]).sort_values("תאריך").tail(num_matches)
    משקולות = list(range(1, len(כל_משחקים) + 1))
    נקודות_משוקללות = משקל_מקסימום = 0
    תוצאות_רשימה = []
    for i, (_, שורה) in enumerate(כל_משחקים.iterrows()):
        משקל = משקולות[i]
        תוצאה = שורה["תוצאה_קבוצה"]
        תוצאות_רשימה.append(תוצאה)
        if תוצאה == "ניצחון": נקודות_משוקללות += 3 * משקל
        elif תוצאה == "תיקו": נקודות_משוקללות += 1 * משקל
        משקל_מקסימום += 3 * משקל
    רצף = 0
    for תוצאה in reversed(תוצאות_רשימה):
        if תוצאה == "ניצחון": רצף += 1
        else: break
    בונוס = 10 if רצף >= 3 else 5 if רצף == 2 else 0
    אחוז = round((נקודות_משוקללות / משקל_מקסימום) * 100) if משקל_מקסימום > 0 else 0
    return {"מומנטום": min(92, אחוז + בונוס), "משחקים": תוצאות_רשימה, "רצף_ניצחונות": רצף}

def קבל_h2h(id_בית, id_חוץ):
    if not id_בית or not id_חוץ: return None
    url = "https://v3.football.api-sports.io/fixtures/headtohead"
    params = {"h2h": f"{id_בית}-{id_חוץ}", "from": "2020-01-01", "to": היום}
    response = requests.get(url, headers=HEADERS, params=params)
    data = response.json()
    if not data.get("response"): return None
    ניצחונות_בית = ניצחונות_חוץ = תיקו = 0
    שערים = []
    משחקים = sorted(data["response"], key=lambda x: x["fixture"]["date"])[-10:]
    for משחק in משחקים:
        בית_id = משחק["teams"]["home"]["id"]
        תב = משחק["teams"]["home"]["winner"]
        תח = משחק["teams"]["away"]["winner"]
        שערי_בית = משחק["goals"]["home"] or 0
        שערי_חוץ = משחק["goals"]["away"] or 0
        שערים.append(שערי_בית + שערי_חוץ)
        if בית_id == id_בית:
            if תב: ניצחונות_בית += 1
            elif תח: ניצחונות_חוץ += 1
            else: תיקו += 1
        else:
            if תח: ניצחונות_בית += 1
            elif תב: ניצחונות_חוץ += 1
            else: תיקו += 1
    return {"מספר_משחקים": len(משחקים), "ניצחונות_בית": ניצחונות_בית,
            "ניצחונות_חוץ": ניצחונות_חוץ, "תיקו": תיקו,
            "ממוצע_שערים": round(sum(שערים)/len(שערים), 2) if שערים else 2.0}

def חשב_poisson(lambda_val, k):
    return (math.exp(-lambda_val) * (lambda_val ** k)) / math.factorial(k)

def חשב_שערים_poisson(קבוצת_בית, קבוצת_חוץ, df):
    משחקי_בית = df[df["בית"] == קבוצת_בית]
    משחקי_חוץ = df[df["חוץ"] == קבוצת_חוץ]
    if len(משחקי_בית) == 0 or len(משחקי_חוץ) == 0: return None
    התקפת_בית = משחקי_בית["שערי בית"].mean()
    הגנת_בית = משחקי_בית["שערי חוץ"].mean()
    התקפת_חוץ = משחקי_חוץ["שערי חוץ"].mean()
    הגנת_חוץ = משחקי_חוץ["שערי בית"].mean()
    lambda_בית = (התקפת_בית + הגנת_חוץ) / 2
    lambda_חוץ = (התקפת_חוץ + הגנת_בית) / 2
    lambda_סה_כ = lambda_בית + lambda_חוץ
    p = {k: חשב_poisson(lambda_סה_כ, k) for k in range(11)}
    p_0_1 = round((p[0] + p[1]) * 100)
    p_2_3 = round((p[2] + p[3]) * 100)
    p_4_plus = round(100 - p_0_1 - p_2_3)
    p_under = round((p[0] + p[1] + p[2]) * 100)
    p_over = round(100 - p_under)
    return {
        "0-1": p_0_1, "2-3": p_2_3, "4+": p_4_plus,
        "under_2.5": p_under, "over_2.5": p_over,
        "lambda_סה_כ": round(lambda_סה_כ, 2)
    }

def חשב_טווח_שערים(קבוצת_בית, קבוצת_חוץ, df):
    """שיטה משולבת — Poisson לטווח + היסטוריה ל-O/U"""
    משחקי_בית = df[df["בית"] == קבוצת_בית]
    משחקי_חוץ = df[df["חוץ"] == קבוצת_חוץ]
    if len(משחקי_בית) == 0 or len(משחקי_חוץ) == 0: return None, None, None
    תוצאת_poisson = חשב_שערים_poisson(קבוצת_בית, קבוצת_חוץ, df)
    if not תוצאת_poisson: return None, None, None
    התפלגות = {"0-1": תוצאת_poisson["0-1"], "2-3": תוצאת_poisson["2-3"], "4+": תוצאת_poisson["4+"]}
    טווח_שערים = max(התפלגות, key=התפלגות.get)
    סה_כ_צפוי = תוצאת_poisson["lambda_סה_כ"]
    return טווח_שערים, round(סה_כ_צפוי, 2), התפלגות

def קבל_קרנות(team_id, league_id, num_matches=5):
    url = "https://v3.football.api-sports.io/fixtures"
    params = {"team": team_id, "league": league_id, "season": SEASON, "last": num_matches, "status": "FT"}
    response = requests.get(url, headers=HEADERS, params=params)
    data = response.json()
    if data.get("errors") or not data.get("response"): return None
    קרנות_לטובת = []
    for משחק in data["response"][:num_matches]:
        fixture_id = משחק["fixture"]["id"]
        url_סטט = "https://v3.football.api-sports.io/fixtures/statistics"
        response_סטט = requests.get(url_סטט, headers=HEADERS, params={"fixture": fixture_id})
        data_סטט = response_סטט.json()
        if not data_סטט.get("response"): continue
        for קבוצה_סטט in data_סטט["response"]:
            if קבוצה_סטט["team"]["id"] == team_id:
                for סטטיסטיקה in קבוצה_סטט["statistics"]:
                    if סטטיסטיקה["type"] == "Corner Kicks":
                        קרנות_לטובת.append(int(סטטיסטיקה["value"] or 0))
    return round(sum(קרנות_לטובת)/len(קרנות_לטובת), 1) if קרנות_לטובת else None

@st.cache_data(ttl=3600)
def קבל_פציעות(team_id, league_id):
    url = "https://v3.football.api-sports.io/injuries"
    params = {"team": team_id, "league": league_id, "season": SEASON}
    response = requests.get(url, headers=HEADERS, params=params)
    data = response.json()
    if data.get("errors") or not data.get("response"): return []
    ממוינים = sorted(data["response"], key=lambda x: x["fixture"]["date"], reverse=True)
    תאריך_אחרון = ממוינים[0]["fixture"]["date"][:10]
    שחקנים_שראינו = set()
    נעדרים = []
    for רשומה in ממוינים:
        if רשומה["fixture"]["date"][:10] != תאריך_אחרון: break
        if רשומה["team"]["id"] != team_id: continue
        player_id = רשומה["player"]["id"]
        if player_id in שחקנים_שראינו: continue
        שחקנים_שראינו.add(player_id)
        נעדרים.append({"שם": רשומה["player"]["name"], "סיבה": רשומה["player"]["reason"]})
    return נעדרים

@st.cache_data(ttl=600)
def קבל_חדשות(שם_קבוצה):
    try:
        url = f"https://news.google.com/rss/search?q={שם_קבוצה}+football&hl=en&gl=US&ceid=US:en"
        response = requests.get(url, timeout=5)
        root = ET.fromstring(response.content)
        חדשות = []
        for item in root.findall(".//item")[:3]:
            כותרת = item.find("title").text
            חדשות.append(כותרת)
        return חדשות
    except: return []

def קבל_דעה_שנייה(קבוצת_בית, קבוצת_חוץ):
    url = "https://football-prediction-api.p.rapidapi.com/api/v2/predictions"
    params = {"market": "classic", "iso_date": היום, "federation": "UEFA"}
    headers = {"X-RapidAPI-Key": RAPIDAPI_KEY, "X-RapidAPI-Host": "football-prediction-api.p.rapidapi.com"}
    response = requests.get(url, headers=headers, params=params)
    data = response.json()
    if isinstance(data, dict) and data.get("error"): return None
    תחזיות = data.get("data", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
    def נרמל(שם): return שם.lower().strip()
    בית_נ = נרמל(קבוצת_בית)
    חוץ_נ = נרמל(קבוצת_חוץ)
    for ת in תחזיות:
        home_api = נרמל(ת.get("home_team", ""))
        away_api = נרמל(ת.get("away_team", ""))
        בית_נמצא = בית_נ in home_api or home_api in בית_נ or any(מ in home_api for מ in בית_נ.split() if len(מ) > 3)
        חוץ_נמצא = חוץ_נ in away_api or away_api in חוץ_נ or any(מ in away_api for מ in חוץ_נ.split() if len(מ) > 3)
        if בית_נמצא and חוץ_נמצא:
            pred = ת.get("prediction", "")
            if pred == "1": pred_טקסט = f"ניצחון {ת['home_team']}"
            elif pred == "2": pred_טקסט = f"ניצחון {ת['away_team']}"
            elif pred == "X": pred_טקסט = "תיקו"
            else: pred_טקסט = "לא ידוע"
            odds = ת.get("odds", {})
            return {"תחזית": pred_טקסט, "תחזית_מספר": pred,
                    "מכרז_בית": odds.get("1","N/A"), "מכרז_תיקו": odds.get("X","N/A"),
                    "מכרז_חוץ": odds.get("2","N/A")}
    return None

def זהה_משבר(קבוצה, df):
    df_ליגה = df[df["ליגה"].isin(list(LEAGUES.keys()))].copy()
    בית = df_ליגה[df_ליגה["בית"] == קבוצה].copy()
    בית["תוצאה_קבוצה"] = בית["תוצאה"].map({"בית":"ניצחון","תיקו":"תיקו","חוץ":"הפסד"})
    חוץ = df_ליגה[df_ליגה["חוץ"] == קבוצה].copy()
    חוץ["תוצאה_קבוצה"] = חוץ["תוצאה"].map({"חוץ":"ניצחון","תיקו":"תיקו","בית":"הפסד"})
    כל_משחקים = pd.concat([בית[["תאריך","תוצאה_קבוצה"]], חוץ[["תאריך","תוצאה_קבוצה"]]]).sort_values("תאריך").tail(6)
    if len(כל_משחקים) < 4: return False, ""
    אחרונים_4 = כל_משחקים.tail(4)["תוצאה_קבוצה"].tolist()
    if אחרונים_4.count("הפסד") >= 3:
        return True, f"⚠️ משבר! {אחרונים_4.count('הפסד')} הפסדות מתוך 4 אחרונים"
    ראשונים_2 = כל_משחקים.head(2)["תוצאה_קבוצה"].tolist()
    אחרונים_2 = כל_משחקים.tail(2)["תוצאה_קבוצה"].tolist()
    if ראשונים_2.count("ניצחון") == 2 and אחרונים_2.count("הפסד") == 2:
        return True, "⚠️ ירידה חדה — בדוק שינויים בקבוצה"
    return False, ""

def חשב_רמזור(ת, דעה_שנייה=None, id_בית=None, id_חוץ=None, ליגה=None):
    # רמזור תוצאה
    הפרש = abs(ת["ציון_בית"] - ת["ציון_חוץ"])
    יש_הסכמה = False
    if דעה_שנייה:
        pred = דעה_שנייה.get("תחזית_מספר", "")
        if pred == "1" and ת["ציון_בית"] > ת["ציון_חוץ"]: יש_הסכמה = True
        elif pred == "2" and ת["ציון_חוץ"] > ת["ציון_בית"]: יש_הסכמה = True
        elif pred == "X" and "תיקו" in ת["המלצה"]: יש_הסכמה = True
    האם_תיקו = "תיקו" in ת["המלצה"]
    if האם_תיקו:
        רמזור_תוצאה, סיבת_תוצאה = "🔴", "תיקו — קשה לחיזוי"
    elif הפרש >= 20 and "גבוה" in ת["ביטחון"] and יש_הסכמה:
        רמזור_תוצאה, סיבת_תוצאה = "🟢", f"הפרש {הפרש} + ביטחון גבוה + דעה שנייה מסכימה"
    elif הפרש >= 15 and ("גבוה" in ת["ביטחון"] or יש_הסכמה):
        רמזור_תוצאה, סיבת_תוצאה = "🟡", f"הפרש {הפרש} + {'ביטחון גבוה' if 'גבוה' in ת['ביטחון'] else 'דעה שנייה מסכימה'}"
    else:
        רמזור_תוצאה, סיבת_תוצאה = "🔴", f"הפרש {הפרש} — לא מספיק ברור"

    # רמזור Over/Under
    התפלגות = ת.get("התפלגות")
    סה_כ_צפוי = ת.get("סה_כ_צפוי")
    if התפלגות and סה_כ_צפוי:
        הכיוון_החזק = max(התפלגות["0-1"], התפלגות["2-3"] + התפלגות["4+"])
        if הכיוון_החזק >= 70 and (סה_כ_צפוי <= 1.5 or סה_כ_צפוי >= 3.5):
            רמזור_ou, סיבת_ou = "🟢", f"התפלגות {הכיוון_החזק}% + ממוצע {סה_כ_צפוי} ברור"
        elif הכיוון_החזק >= 55:
            רמזור_ou, סיבת_ou = "🟡", f"התפלגות {הכיוון_החזק}% — בינוני"
        else:
            רמזור_ou, סיבת_ou = "🔴", f"התפלגות לא ברורה ({הכיוון_החזק}%)"
    else:
        רמזור_ou, סיבת_ou = "🔴", "אין מספיק נתונים"

    # רמזור קרנות
    if id_בית and id_חוץ and ליגה:
        league_id = LEAGUES.get(ליגה, 39)
        def קבל_רשימת_קרנות(team_id, lg_id):
            url = "https://v3.football.api-sports.io/fixtures"
            params = {"team": team_id, "league": lg_id, "season": SEASON, "last": 5, "status": "FT"}
            response = requests.get(url, headers=HEADERS, params=params)
            data = response.json()
            if data.get("errors") or not data.get("response"): return []
            קרנות_רשימה = []
            for משחק in data["response"][:5]:
                fixture_id = משחק["fixture"]["id"]
                url_סטט = "https://v3.football.api-sports.io/fixtures/statistics"
                response_סטט = requests.get(url_סטט, headers=HEADERS, params={"fixture": fixture_id})
                data_סטט = response_סטט.json()
                if not data_סטט.get("response"): continue
                for קבוצה_סטט in data_סטט["response"]:
                    if קבוצה_סטט["team"]["id"] == team_id:
                        for סטטיסטיקה in קבוצה_סטט["statistics"]:
                            if סטטיסטיקה["type"] == "Corner Kicks":
                                קרנות_רשימה.append(int(סטטיסטיקה["value"] or 0))
            return קרנות_רשימה

        רשימת_בית = קבל_רשימת_קרנות(id_בית, league_id)
        רשימת_חוץ = קבל_רשימת_קרנות(id_חוץ, league_id)

        def סטייה(רשימה):
            if len(רשימה) < 2: return 999
            try: return round(statistics.stdev(רשימה), 1)
            except: return 999

        סטיית_בית = סטייה(רשימת_בית)
        סטיית_חוץ = סטייה(רשימת_חוץ)
        סטייה_ממוצעת = round((סטיית_בית + סטיית_חוץ) / 2, 1) if סטיית_בית != 999 and סטיית_חוץ != 999 else 999
        קרנות_צפויות = ת.get("קרנות_סה_כ", 0) or 0

        if סטייה_ממוצעת == 999:
            רמזור_קרנות, סיבת_קרנות = "🔴", "אין מספיק נתונים בליגה זו"
        elif סטייה_ממוצעת <= 2.0 and (קרנות_צפויות < 8 or קרנות_צפויות > 12):
            רמזור_קרנות, סיבת_קרנות = "🟢", f"עקבי (סטייה {סטייה_ממוצעת}) + ממוצע ברור {קרנות_צפויות}"
        elif סטייה_ממוצעת <= 3.5:
            רמזור_קרנות, סיבת_קרנות = "🟡", f"בינוני עקבי (סטייה {סטייה_ממוצעת})"
        else:
            רמזור_קרנות, סיבת_קרנות = "🔴", f"לא עקבי (סטייה {סטייה_ממוצעת})"
    else:
        רמזור_קרנות, סיבת_קרנות = "🔴", "ID חסר"

    return {
        "תוצאה": {"רמזור": רמזור_תוצאה, "סיבה": סיבת_תוצאה},
        "over_under": {"רמזור": רמזור_ou, "סיבה": סיבת_ou},
        "קרנות": {"רמזור": רמזור_קרנות, "סיבה": סיבת_קרנות},
    }


# ===================== תיעוד ל-Google Sheets =====================
SHEET_ID = "1n2yRVm8aw8b_rliXOJ0COqd2v1fjkDeFePOj-oSsl7M"
TAB_לוג = "לוג_אפליקציה"
כותרות_לוג = [
    "תאריך ניתוח", "ליגה", "בית", "חוץ", "המלצה", "ביטחון",
    "ציון בית", "ציון חוץ", "רמזור תוצאה", "טווח שערים", "סה\"כ שערים צפוי",
    "Over/Under", "רמזור O/U", "קרנות צפוי", "טווח קרנות", "רמזור קרנות", "דעה שנייה",
    "תוצאה בפועל", "שערי בית בפועל", "שערי חוץ בפועל", "קרנות בפועל", "פגיעה"
]

@st.cache_resource
def חבר_גיליון():
    מידע = json.loads(st.secrets["GCP_JSON"])
    הרשאות = Credentials.from_service_account_info(
        מידע, scopes=["https://www.googleapis.com/auth/spreadsheets"])
    gc = gspread.authorize(הרשאות)
    sh = gc.open_by_key(SHEET_ID)
    try:
        ws = sh.worksheet(TAB_לוג)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=TAB_לוג, rows=2000, cols=len(כותרות_לוג))
        ws.append_row(כותרות_לוג)
    return ws

def _נקה(x):
    if x is None: return ""
    if hasattr(x, "item"): return x.item()
    return x

def תעד_תחזית(שורה):
    """מחזיר (הצלחה, הודעה). לא מפיל את האפליקציה אם משהו נכשל."""
    if "GCP_JSON" not in st.secrets:
        return False, "התיעוד ל-Sheets לא מוגדר (חסר GCP_JSON ב-Secrets)"
    try:
        ws = חבר_גיליון()
        שורה = [_נקה(x) for x in שורה]
        קיימות = ws.get_all_values()
        מפתח = [str(x) for x in שורה[:4]]
        if any(r[:4] == מפתח for r in קיימות[1:]):
            return True, "התחזית כבר מתועדת היום (לא נוספה שורה כפולה)"
        ws.append_row(שורה, value_input_option="USER_ENTERED")
        return True, "התחזית תועדה ב-Google Sheets ✅"
    except Exception as e:
        return False, f"שגיאה בתיעוד ל-Sheets: {e}"

st.title("⚽ מנתח משחקי כדורגל")
st.markdown(f"*נתונים עדכניים — {לפני_חודשיים} עד {היום} | עונה {SEASON}*")

with st.spinner("טוען נתונים..."):
    df, שגיאות_api = טען_נתונים()
    טבלאות = {ל: קבל_מצב_טבלה(league_id) for ל, league_id in LEAGUES.items()}

# === בדיקת תקינות: אם אין נתונים — מציגים אבחון במקום לקרוס ===
if df.empty:
    st.error(f"לא התקבלו משחקים מה-API (עונה {SEASON}, {לפני_חודשיים} עד {היום}).")
    if שגיאות_api:
        st.markdown("**שגיאות שהוחזרו מה-API:**")
        for ש in שגיאות_api:
            st.code(ש)
        st.info("אם מופיעה שגיאת תוכנית (Plan/Free) או חריגה ממכסה — זו המגבלה של ה-API ולא של הקוד.")
    else:
        st.info("ה-API ענה תקין אבל בלי משחקים בטווח התאריכים (כנראה פגרה). אפשר להרחיב את הטווח ב-לפני_חודשיים.")
    if st.button("🔄 נקה מטמון ונסה שוב"):
        st.cache_data.clear()
        st.rerun()
    st.stop()

if שגיאות_api:
    with st.expander(f"⚠️ שגיאות חלקיות מה-API ({len(שגיאות_api)})"):
        for ש in שגיאות_api:
            st.code(ש)

קבוצות_לפי_ליגה = {ל: sorted(df[df["ליגה"] == ל]["בית"].unique().tolist()) for ל in LEAGUES.keys()}
קבוצות_לפי_ליגה = {ל: ק for ל, ק in קבוצות_לפי_ליגה.items() if ק}

קבוצות_ids_סטטי = {
    # אנגליה
    "Liverpool": 40, "Arsenal": 42, "Manchester City": 50, "Chelsea": 49,
    "Tottenham": 47, "Manchester United": 33, "Newcastle": 34, "Aston Villa": 66,
    "Brighton": 51, "West Ham": 48, "Wolves": 39, "Crystal Palace": 52,
    "Fulham": 36, "Brentford": 55, "Nottingham Forest": 65, "Everton": 45,
    "Leicester": 46, "Southampton": 41, "Ipswich": 57, "Bournemouth": 35,
    # ספרד
    "Real Madrid": 541, "Barcelona": 529, "Atletico Madrid": 530, "Sevilla": 536,
    "Real Betis": 543, "Valencia": 532, "Athletic Club": 531, "Villarreal": 533,
    "Real Sociedad": 548, "Girona": 547, "Osasuna": 727, "Getafe": 546,
    "Rayo Vallecano": 728, "Mallorca": 538, "Las Palmas": 534, "Celta Vigo": 542,
    "Alaves": 720, "Leganes": 723, "Espanyol": 544, "Valladolid": 724,
    # גרמניה
    "Bayern München": 157, "Borussia Dortmund": 165, "Bayer Leverkusen": 168,
    "RB Leipzig": 173, "Eintracht Frankfurt": 169, "VfB Stuttgart": 172,
    "SC Freiburg": 160, "Werder Bremen": 162, "1899 Hoffenheim": 167,
    "Borussia Mönchengladbach": 163, "Union Berlin": 164, "FC Augsburg": 170,
    "VfL Wolfsburg": 161, "FSV Mainz 05": 178, "Holstein Kiel": 176,
    "FC St. Pauli": 182, "VfL Bochum": 166, "1. FC Heidenheim": 180,
    # איטליה
    "Inter": 505, "AC Milan": 489, "Juventus": 496, "Napoli": 492,
    "Atalanta": 499, "Lazio": 487, "AS Roma": 497, "Fiorentina": 502,
    "Bologna": 500, "Torino": 503, "Lecce": 867, "Udinese": 494,
    "Genoa": 495, "Cagliari": 490, "Hellas Verona": 504,
    "Sassuolo": 488, "Como": 895, "Parma": 523,
    "Cremonese": 520, "Pisa": 801,
    # צרפת
    "Angers": 77, "Lille": 79, "Lyon": 80, "Marseille": 81,
    "Nantes": 83, "Nice": 84, "Paris Saint Germain": 85, "Monaco": 91,
    "Rennes": 94, "Strasbourg": 95, "Toulouse": 96, "Lorient": 97,
    "Stade Brestois 29": 106, "Auxerre": 108, "Le Havre": 111,
    "Metz": 112, "Paris FC": 114, "Lens": 116,
    # הולנד
    "PEC Zwolle": 193, "Ajax": 194, "Willem II": 195, "Excelsior": 196,
    "PSV Eindhoven": 197, "De Graafschap": 199, "AZ Alkmaar": 201,
    "Groningen": 202, "NAC Breda": 203, "Fortuna Sittard": 205,
    "Heracles": 206, "Utrecht": 207, "Feyenoord": 209, "Heerenveen": 210,
    "GO Ahead Eagles": 410, "NEC Nijmegen": 413, "Roda": 414, "Twente": 415,
    "FC Volendam": 416, "Waalwijk": 417, "Almere City FC": 419,
    "Den Bosch": 421, "Sparta Rotterdam": 426, "Telstar": 427,
    # ישראל
    "Hapoel Beer Sheva": 563, "Maccabi Tel Aviv": 604, "Beitar Jerusalem": 657,
    "Hapoel Haifa": 2253, "Maccabi Haifa": 4195, "Bnei Sakhnin": 4481,
    "Hapoel Katamon": 4486, "Hapoel Petah Tikva": 4488, "Hapoel Tel Aviv": 4501,
    "Maccabi Netanya": 4505, "Ashdod": 4507, "Ironi Kiryat Shmona": 4510,
    "Ironi Tiberias": 6181, "Maccabi Bnei Raina": 6186,
}

# IDs דינמיים מהנתונים עצמם (מכסה קבוצות שעלו/ירדו) — גוברים על הרשימה הסטטית
קבוצות_ids = dict(קבוצות_ids_סטטי)
for _שם, _id in list(zip(df["בית"], df["בית_id"])) + list(zip(df["חוץ"], df["חוץ_id"])):
    if pd.notna(_id):
        קבוצות_ids[_שם] = int(_id)

col1, col2, col3 = st.columns(3)
with col1:
    ליגה = st.selectbox("ליגה", list(קבוצות_לפי_ליגה.keys()))
with col2:
    קבוצת_בית = st.selectbox("קבוצת בית", קבוצות_לפי_ליגה[ליגה])
with col3:
    אפשרויות_חוץ = [ק for ק in קבוצות_לפי_ליגה[ליגה] if ק != קבוצת_בית]
    קבוצת_חוץ = st.selectbox("קבוצת חוץ", אפשרויות_חוץ)

if st.button("🔍 נתח משחק", type="primary", use_container_width=True):
    id_בית = קבוצות_ids.get(קבוצת_בית)
    id_חוץ = קבוצות_ids.get(קבוצת_חוץ)
    league_id = LEAGUES[ליגה]

    with st.spinner("מנתח..."):
        מומנטום_בית = חשב_מומנטום(קבוצת_בית, df)
        מומנטום_חוץ = חשב_מומנטום(קבוצת_חוץ, df)
        בונוס_בית, תיאור_טבלה_בית = חשב_ציון_טבלה(קבוצת_בית, ליגה, טבלאות)
        בונוס_חוץ, תיאור_טבלה_חוץ = חשב_ציון_טבלה(קבוצת_חוץ, ליגה, טבלאות)
        ציון_בית = min(100, מומנטום_בית["מומנטום"] + בונוס_בית + 7)
        ציון_חוץ = min(100, מומנטום_חוץ["מומנטום"] + בונוס_חוץ)
        h2h = קבל_h2h(id_בית, id_חוץ)
        טווח_שערים, סה_כ_צפוי, התפלגות = חשב_טווח_שערים(קבוצת_בית, קבוצת_חוץ, df)
        if h2h and סה_כ_צפוי: סה_כ_צפוי = round((סה_כ_צפוי + h2h["ממוצע_שערים"]) / 2, 2)
        נעדרים_בית = קבל_פציעות(id_בית, league_id) if id_בית else []
        נעדרים_חוץ = קבל_פציעות(id_חוץ, league_id) if id_חוץ else []
        קרנות_בית = קבל_קרנות(id_בית, league_id) if id_בית else None
        קרנות_חוץ = קבל_קרנות(id_חוץ, league_id) if id_חוץ else None
        קרנות_סה_כ = round(קרנות_בית + קרנות_חוץ, 1) if קרנות_בית and קרנות_חוץ else None
        טווח_קרנות = "0-8" if קרנות_סה_כ and קרנות_סה_כ < 9 else "9-11" if קרנות_סה_כ and קרנות_סה_כ < 12 else "12+"
        דעה_שנייה = קבל_דעה_שנייה(קבוצת_בית, קבוצת_חוץ)
        משבר_בית, הודעת_משבר_בית = זהה_משבר(קבוצת_בית, df)
        משבר_חוץ, הודעת_משבר_חוץ = זהה_משבר(קבוצת_חוץ, df)
        חדשות_בית = קבל_חדשות(קבוצת_בית)
        חדשות_חוץ = קבל_חדשות(קבוצת_חוץ)

        הפרש = ציון_בית - ציון_חוץ
        נטייה_לתיקו = 0
        if h2h and h2h["תיקו"] >= 3: נטייה_לתיקו += 15
        if (40 < ציון_בית < 70 and 40 < ציון_חוץ < 70): נטייה_לתיקו += 10
        if abs(הפרש) < 8: נטייה_לתיקו += 10
        סף = max(5, 18 - נטייה_לתיקו)

        if הפרש > סף:
            המלצה = f"ניצחון {קבוצת_בית}"
            ביטחון = "גבוה 🔥" if הפרש > 25 else "בינוני ⚡"
            צבע = "green"
        elif הפרש < -סף:
            המלצה = f"ניצחון {קבוצת_חוץ}"
            ביטחון = "גבוה 🔥" if הפרש < -25 else "בינוני ⚡"
            צבע = "green"
        else:
            המלצה = "תיקו סביר"
            ביטחון = "בינוני ⚡"
            צבע = "orange"

        # Over/Under לפי היסטוריה (56% דיוק)
        def אחוז_over(משחקים):
            ס = משחקים["שערי בית"] + משחקים["שערי חוץ"]
            n = len(ס)
            if n == 0: return 50
            return round((ס > 2).sum() / n * 100)
        משחקי_בית_ou = df[df["בית"] == קבוצת_בית]
        משחקי_חוץ_ou = df[df["חוץ"] == קבוצת_חוץ]
        אחוז_over_ממוצע = round((אחוז_over(משחקי_בית_ou) + אחוז_over(משחקי_חוץ_ou)) / 2)
        if אחוז_over_ממוצע >= 50:
            over_under = f"Over 2.5 ⚽ ({אחוז_over_ממוצע}%)"
        else:
            over_under = f"Under 2.5 🔒 ({100-אחוז_over_ממוצע}%)"

        הסכמה = False
        if דעה_שנייה:
            pred = דעה_שנייה["תחזית_מספר"]
            if pred == "1" and קבוצת_בית.lower() in המלצה.lower(): הסכמה = True
            elif pred == "2" and קבוצת_חוץ.lower() in המלצה.lower(): הסכמה = True
            elif pred == "X" and "תיקו" in המלצה: הסכמה = True
        if הסכמה and "גבוה" in ביטחון: ביטחון = "גבוה מאוד 🔥🔥"

        ת_לרמזור = {
            "ציון_בית": ציון_בית, "ציון_חוץ": ציון_חוץ,
            "ביטחון": ביטחון, "המלצה": המלצה,
            "התפלגות": התפלגות, "סה_כ_צפוי": סה_כ_צפוי,
            "קרנות_סה_כ": קרנות_סה_כ
        }
        רמזור = חשב_רמזור(ת_לרמזור, דעה_שנייה, id_בית, id_חוץ, ליגה)

    st.markdown("---")
    st.subheader(f"🏟️ {קבוצת_בית} נגד {קבוצת_חוץ} | {ליגה}")

    col_בית, col_חוץ = st.columns(2)

    with col_בית:
        st.markdown(f"### 📈 {קבוצת_בית}")
        st.metric("ציון סופי", f"{ציון_בית}%", f"מומנטום {מומנטום_בית['מומנטום']}%")
        st.caption(תיאור_טבלה_בית)
        st.caption(f"רצף: {מומנטום_בית['רצף_ניצחונות']} ניצחונות | {מומנטום_בית['משחקים']}")
        if משבר_בית:
            st.error(הודעת_משבר_בית)
        if נעדרים_בית:
            with st.expander(f"🏥 פציעות ({len(נעדרים_בית)})"):
                for נ in נעדרים_בית:
                    st.write(f"❌ {נ['שם']} | {נ['סיבה']}")
        if חדשות_בית:
            with st.expander("📰 חדשות"):
                for ח in חדשות_בית:
                    st.write(f"• {ח[:100]}")

    with col_חוץ:
        st.markdown(f"### 📉 {קבוצת_חוץ}")
        st.metric("ציון סופי", f"{ציון_חוץ}%", f"מומנטום {מומנטום_חוץ['מומנטום']}%")
        st.caption(תיאור_טבלה_חוץ)
        st.caption(f"רצף: {מומנטום_חוץ['רצף_ניצחונות']} ניצחונות | {מומנטום_חוץ['משחקים']}")
        if משבר_חוץ:
            st.error(הודעת_משבר_חוץ)
        if נעדרים_חוץ:
            with st.expander(f"🏥 פציעות ({len(נעדרים_חוץ)})"):
                for נ in נעדרים_חוץ:
                    st.write(f"❌ {נ['שם']} | {נ['סיבה']}")
        if חדשות_חוץ:
            with st.expander("📰 חדשות"):
                for ח in חדשות_חוץ:
                    st.write(f"• {ח[:100]}")

    st.markdown("---")

    col1, col2, col3 = st.columns(3)
    with col1:
        if h2h:
            st.info(f"🔄 H2H: {h2h['ניצחונות_בית']}W / {h2h['תיקו']}D / {h2h['ניצחונות_חוץ']}L | ממוצע {h2h['ממוצע_שערים']} שערים")
    with col2:
        if סה_כ_צפוי:
            st.info(f"⚽ שערים: {סה_כ_צפוי} → {טווח_שערים} | {over_under}")
            if התפלגות:
                st.caption(f"0-1: {התפלגות['0-1']}% | 2-3: {התפלגות['2-3']}% | 4+: {התפלגות['4+']}%")
    with col3:
        if קרנות_סה_כ:
            st.info(f"🚩 קרנות: {קרנות_סה_כ} → {טווח_קרנות}")

    st.markdown("---")
    st.subheader("🚦 רמזור")
    col_ר1, col_ר2, col_ר3 = st.columns(3)
    with col_ר1:
        st.metric("🎯 תוצאה", רמזור["תוצאה"]["רמזור"])
        st.caption(רמזור["תוצאה"]["סיבה"])
    with col_ר2:
        st.metric("⚽ Over/Under", רמזור["over_under"]["רמזור"])
        st.caption(רמזור["over_under"]["סיבה"])
    with col_ר3:
        st.metric("🚩 קרנות", רמזור["קרנות"]["רמזור"])
        st.caption(רמזור["קרנות"]["סיבה"])

    st.markdown("---")

    if דעה_שנייה:
        if הסכמה:
            st.success(f"🔮 דעה שנייה: ✅ מסכימים! | {דעה_שנייה['תחזית']} | יחסים: בית {דעה_שנייה['מכרז_בית']} | תיקו {דעה_שנייה['מכרז_תיקו']} | חוץ {דעה_שנייה['מכרז_חוץ']}")
        else:
            st.warning(f"🔮 דעה שנייה: ⚠️ חלוקי דעות | {דעה_שנייה['תחזית']} | יחסים: בית {דעה_שנייה['מכרז_בית']} | תיקו {דעה_שנייה['מכרז_תיקו']} | חוץ {דעה_שנייה['מכרז_חוץ']}")

    if צבע == "green":
        st.success(f"🎯 המלצה: {המלצה} | 💪 ביטחון: {ביטחון}")
    else:
        st.warning(f"🎯 המלצה: {המלצה} | 💪 ביטחון: {ביטחון}")

    # תיעוד אוטומטי ל-Google Sheets
    שורה_ללוג = [
        היום, ליגה, קבוצת_בית, קבוצת_חוץ, המלצה, ביטחון,
        ציון_בית, ציון_חוץ, רמזור["תוצאה"]["רמזור"],
        טווח_שערים, סה_כ_צפוי, over_under, רמזור["over_under"]["רמזור"],
        קרנות_סה_כ, טווח_קרנות if קרנות_סה_כ else "", רמזור["קרנות"]["רמזור"],
        דעה_שנייה["תחזית"] if דעה_שנייה else "",
        "", "", "", "", ""
    ]
    הצלחה_תיעוד, הודעת_תיעוד = תעד_תחזית(שורה_ללוג)
    if הצלחה_תיעוד:
        st.caption(הודעת_תיעוד)
    else:
        st.warning(הודעת_תיעוד)
