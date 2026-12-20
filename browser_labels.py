"""Exact accessible names for location controls, and stop-only browser warnings."""

import re


# Only whole button labels. Do not accept partial text, sharing actions, settings,
# requests for permission, or an unqualified "location" or "position".
_LOCATION_NAMES = {
    "ar": ("موقعك", "موقعي", "موقعك الجغرافي"),
    "az": ("Məkanınız", "Mənim məkanım"),
    "bg": ("Вашето местоположение", "Моето местоположение"),
    "cs": ("Vaše poloha", "Moje poloha"),
    "da": ("Din placering", "Min placering"),
    "de": ("Mein Standort", "Dein Standort", "Ihr Standort"),
    "el": ("Η τοποθεσία σας", "Η τοποθεσία μου"),
    "en": ("Your location", "My location"),
    "es": ("Tu ubicación", "Mi ubicación"),
    "et": ("Teie asukoht", "Minu asukoht"),
    "fi": ("Oma sijainti", "Sijaintisi"),
    "fr": ("Votre position", "Ma position"),
    "he": ("המיקום שלך", "המיקום שלי"),
    "hr": ("Vaša lokacija", "Moja lokacija"),
    "hu": ("Az Ön tartózkodási helye", "Saját pozíció"),
    "id": ("Lokasi Anda", "Lokasi saya"),
    "is": ("Staðsetning þín", "Staðsetning mín"),
    "it": ("La tua posizione", "La mia posizione"),
    "ja": ("現在地", "現在地を表示"),
    "ko": ("내 위치", "현재 위치"),
    "lt": ("Jūsų vietovė", "Mano vieta", "Jūsų vieta"),
    "lv": ("Jūsu atrašanās vieta", "Mana atrašanās vieta"),
    "mn": ("Таны байршил", "Миний байршил"),
    "nb": ("Posisjonen din", "Min posisjon"),
    "nl": ("Je locatie", "Uw locatie", "Mijn locatie"),
    "pl": ("Twoja lokalizacja", "Moja lokalizacja"),
    "pt": ("Seu local", "Sua localização", "A sua localização", "Minha localização"),
    "ro": ("Locația ta", "Locația mea"),
    "ru": ("Ваше местоположение", "Мое местоположение", "Моё местоположение"),
    "sk": ("Vaša poloha", "Moja poloha"),
    "sl": ("Vaša lokacija", "Moja lokacija"),
    "sr": ("Ваша локација", "Моја локација", "Vaša lokacija", "Moja lokacija"),
    "sv": ("Din plats", "Min plats"),
    "th": ("ตำแหน่งของคุณ", "ตำแหน่งของฉัน"),
    "tr": ("Konumunuz", "Konumum", "Bulunduğunuz konum"),
    "uk": ("Ваше місцезнаходження", "Моє місцезнаходження"),
    "ur": ("آپ کا مقام", "میرا مقام"),
    "vi": ("Vị trí của bạn", "Vị trí của tôi"),
    "zh": ("我的位置", "您的位置", "你的位置"),
}


# These patterns are also evaluated in Chromium. Use JS-compatible anchors and
# literal spaces so no Python-specific regex syntax crosses that boundary.
def _alternatives(names):
    return "|".join(re.escape(name).replace(r"\ ", " ") for name in dict.fromkeys(names))


LOCATION = re.compile("^(?:" + _alternatives(
    name for choices in _LOCATION_NAMES.values() for name in choices
) + ")$", re.I)


# These text checks only stop the diagnostic. Structural URL, form, response
# and challenge checks remain in force regardless of the interface language.
CONSENT = re.compile(_alternatives((
    "Before you continue to Google", "在继续访问 Google", "在繼續使用 Google",
    "Prima di continuare su Google", "Google'a devam etmeden önce", "Google’a devam etmeden önce",
    "Avant d'accéder à Google", "Avant d’accéder à Google", "Antes de ir a Google",
    "Antes de continuar para o Google", "Bevor Sie zu Google weitergehen",
    "Bevor du zu Google weitergehst", "Voordat je doorgaat naar Google",
    "Zanim przejdziesz do Google", "Прежде чем перейти к Google",
    "Google に移動する前に", "Google을 계속 사용하기 전에",
)), re.I)

CAPTCHA = re.compile(_alternatives((
    "unusual traffic", "not a robot", "异常流量", "異常流量", "不是机器人", "不是機器人",
    "traffico insolito", "non sono un robot", "olağan dışı trafik", "olağandışı trafik",
    "ben robot değilim", "trafic inhabituel", "je ne suis pas un robot",
    "ungewöhnlichen Datenverkehr", "ich bin kein Roboter", "tráfico inusual", "no soy un robot",
    "tráfego incomum", "não sou um robô", "ongebruikelijk verkeer", "ik ben geen robot",
    "nietypowy ruch", "nie jestem robotem", "я не робот", "ロボットではありません", "로봇이 아닙니다",
)), re.I)
