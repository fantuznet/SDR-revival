"""Which country a call sign prefix belongs to, worldwide.

SERIES is the table of allocation of international call sign series that the
ITU publishes (Radio Regulations, Appendix 42), read as the first one or two
characters of a call, with the ISO 3166 code of the administration:
https://www.itu.int/en/ITU-R/terrestrial/fmd/Pages/call_sign_series.aspx

AREAS adds what the ITU table does not say and amateurs know from their
prefix lists: which part of a country, or which territory of it, a longer
prefix stands for (GM Scotland, KH6 Hawaii, FG Guadeloupe). The longest
match wins. Calls of international organisations (4U, C7, 4Y) stand for no
country and are left out. So is PJ alone, because three countries share it.
"""

from __future__ import annotations

# ISO code: the prefixes. A pair "AA-AL" runs over the second character,
# letters first and then digits; "K" alone stands for every call with a K.
SERIES = """
US: AA-AL K N W
ES: AM-AO EA-EH
PK: AP-AS 6P-6S
IN: AT-AW VT-VW 8T-8Y
AU: AX VH-VN VZ
AR: AY-AZ LO-LW L2-L9
BW: A2 8O
TO: A3
OM: A4
BT: A5
AE: A6
QA: A7
LR: A8 D5 EL 5L-5M 6Z
BH: A9
CN: B XS 3H-3U
CL: CA-CE XQ-XR 3G
CA: CF-CK CY-CZ VA-VG VO VX-VY XJ-XO
CU: CL-CM CO T4
MA: CN 5C-5G
BO: CP
PT: CQ-CU
UY: CV-CX
NR: C2
AD: C3
CY: C4 H2 P3 5B
GM: C5
BS: C6
MZ: C8-C9
DE: DA-DR Y2-Y9
KR: DS-DT D7-D9 HL 6K-6N
PH: DU-DZ 4D-4I
AO: D2-D3
CV: D4
KM: D6
IE: EI-EJ
AM: EK
UA: EM-EO UR-UZ
IR: EP-EQ 9B-9D
MD: ER
EE: ES
ET: ET 9E-9F
BY: EU-EW
KG: EX
TJ: EY
TM: EZ
TH: E2 HS
ER: E3
PS: E4
CK: E5
NU: E6
BA: E7
FR: F HW-HY TH TK TM TO-TQ TV-TX
GB: G M 2 VP-VQ VS ZB-ZJ ZN-ZO ZQ
HU: HA HG
CH: HB HE
EC: HC-HD
PL: HF SN-SR 3Z
HT: HH 4V
DO: HI
CO: HJ-HK 5J-5K
KP: HM P5-P9
IQ: HN YI
PA: HO-HP H3 H8-H9 3E-3F
HN: HQ-HR
NI: HT H6-H7 YN
SV: HU YS
VA: HV
SA: HZ 7Z 8Z
SB: H4
IT: I
JP: JA-JS 7J-7N 8J-8N
MN: JT-JV
NO: JW-JX LA-LN 3Y
JO: JY
ID: JZ PK-PO YB-YH 7A-7I 8A-8I
DJ: J2
GD: J3
GR: J4 SV-SZ
GW: J5
LC: J6
DM: J7
VC: J8
LU: LX
LT: LY
BG: LZ
PE: OA-OC 4T
LB: OD
AT: OE
FI: OF-OJ
CZ: OK-OL
SK: OM
BE: ON-OT
DK: OU-OZ XP 5P-5Q
NL: PA-PI
BR: PP-PY ZV-ZZ
SR: PZ
PG: P2
AW: P4
RU: R UA-UI
SE: SA-SM 7S 8S
SD: ST 6T-6U
EG: SU 6A-6B
BD: S2-S3
SI: S5
SG: S6 9V
SC: S7
ZA: S8 ZR-ZU
ST: S9
TR: TA-TC YM
GT: TD TG
CR: TE TI
IS: TF
CM: TJ
CF: TL
CG: TN
GA: TR
TN: TS 3V
TD: TT
CI: TU
BJ: TY
ML: TZ
TV: T2
KI: T3
SO: T5 6O
AF: T6 YA
SM: T7
PW: T8
UZ: UJ-UM
KZ: UN-UQ
HK: VR
AG: V2
BZ: V3
KN: V4
NA: V5
FM: V6
MH: V7
BN: V8
MX: XA-XI 4A-4C 6D-6J
BF: XT
KH: XU
VN: XV 3W
LA: XW
MO: XX
MM: XY-XZ
VU: YJ
SY: YK 6C
LV: YL
RO: YO-YR
RS: YT-YU
VE: YV-YY 4M
AL: ZA
NZ: ZK-ZM
PY: ZP
ZW: Z2
MK: Z3
SS: Z8
MC: 3A
MU: 3B
GQ: 3C
GN: 3X
AZ: 4J-4K
GE: 4L
ME: 4O
LK: 4P-4S
TL: 4W
IL: 4X 4Z
LY: 5A
TZ: 5H-5I
NG: 5N-5O
MG: 5R-5S 6X
MR: 5T
NE: 5U
TG: 5V
WS: 5W
UG: 5X
KE: 5Y-5Z
SN: 6V-6W
JM: 6Y
YE: 7O
LS: 7P
MW: 7Q
DZ: 7R 7T-7Y
BB: 8P
MV: 8Q
GY: 8R
HR: 9A
GH: 9G
MT: 9H
ZM: 9I-9J
KW: 9K
SL: 9L
MY: 9M 9W
NP: 9N
CD: 9O-9T
BI: 9U
RW: 9X
TT: 9Y-9Z
"""

# Prefix: (ISO code, name). A "?" in front stands for the American A, K, N
# and W. Two series are shared at the third character (3D, SS).
_AREAS = """
HB0 LI Liechtenstein
TK FR Corsica
IS0 IT Sardinia
IM0 IT Sardinia
G GB England
M GB England
2E GB England
GM GB Scotland
GS GB Scotland
MM GB Scotland
MS GB Scotland
2M GB Scotland
GW GB Wales
GC GB Wales
MW GB Wales
MC GB Wales
2W GB Wales
GI GB Northern Ireland
GN GB Northern Ireland
MI GB Northern Ireland
MN GB Northern Ireland
2I GB Northern Ireland
GD IM Isle of Man
GT IM Isle of Man
MD IM Isle of Man
MT IM Isle of Man
2D IM Isle of Man
GJ JE Jersey
GH JE Jersey
MJ JE Jersey
MH JE Jersey
2J JE Jersey
GU GG Guernsey
GP GG Guernsey
MU GG Guernsey
MP GG Guernsey
2U GG Guernsey
?L US Alaska
?H6 US Hawaii
?H7 US Hawaii
?H0 MP Northern Mariana Islands
?H2 GU Guam
?H8 AS American Samoa
?H1 UM US islands in the Pacific
?H3 UM US islands in the Pacific
?H4 UM US islands in the Pacific
?H5 UM US islands in the Pacific
?H9 UM US islands in the Pacific
?P1 UM US islands in the Caribbean
?P5 UM US islands in the Caribbean
?P2 VI US Virgin Islands
?P3 PR Puerto Rico
?P4 PR Puerto Rico
FG GP Guadeloupe
FM MQ Martinique
FY GF French Guiana
FR RE Reunion
FH YT Mayotte
FK NC New Caledonia
FO PF French Polynesia
FP PM Saint Pierre and Miquelon
FS MF Saint Martin
FJ BL Saint Barthelemy
FW WF Wallis and Futuna
FT TF French Southern Territories
OX GL Greenland
XP GL Greenland
OY FO Faroe Islands
JW SJ Svalbard
JX SJ Jan Mayen
PJ2 CW Curacao
PJ4 BQ Caribbean Netherlands
PJ5 BQ Caribbean Netherlands
PJ6 BQ Caribbean Netherlands
PJ7 SX Sint Maarten
VP2E AI Anguilla
VP2M MS Montserrat
VP2V VG British Virgin Islands
VP5 TC Turks and Caicos Islands
VP6 PN Pitcairn
VP8 FK Falkland Islands
VP9 BM Bermuda
VQ9 IO British Indian Ocean Territory
ZB GI Gibraltar
ZD SH Saint Helena
ZF KY Cayman Islands
ZK3 TK Tokelau
BM TW Taiwan
BN TW Taiwan
BO TW Taiwan
BP TW Taiwan
BQ TW Taiwan
BU TW Taiwan
BV TW Taiwan
BW TW Taiwan
BX TW Taiwan
Z6 XK Kosovo
3D2 FJ Fiji
3DA SZ Eswatini
SSA EG Egypt
"""

# How the ISO codes above are shown.
NAMES = {
    "AD": "Andorra",
    "AE": "United Arab Emirates",
    "AF": "Afghanistan",
    "AG": "Antigua and Barbuda",
    "AL": "Albania",
    "AM": "Armenia",
    "AO": "Angola",
    "AR": "Argentina",
    "AT": "Austria",
    "AU": "Australia",
    "AW": "Aruba",
    "AZ": "Azerbaijan",
    "BA": "Bosnia and Herzegovina",
    "BB": "Barbados",
    "BD": "Bangladesh",
    "BE": "Belgium",
    "BF": "Burkina Faso",
    "BG": "Bulgaria",
    "BH": "Bahrain",
    "BI": "Burundi",
    "BJ": "Benin",
    "BN": "Brunei",
    "BO": "Bolivia",
    "BR": "Brazil",
    "BS": "Bahamas",
    "BT": "Bhutan",
    "BW": "Botswana",
    "BY": "Belarus",
    "BZ": "Belize",
    "CA": "Canada",
    "CD": "DR Congo",
    "CF": "Central African Republic",
    "CG": "Congo",
    "CH": "Switzerland",
    "CI": "Ivory Coast",
    "CK": "Cook Islands",
    "CL": "Chile",
    "CM": "Cameroon",
    "CN": "China",
    "CO": "Colombia",
    "CR": "Costa Rica",
    "CU": "Cuba",
    "CV": "Cape Verde",
    "CY": "Cyprus",
    "CZ": "Czechia",
    "DE": "Germany",
    "DJ": "Djibouti",
    "DK": "Denmark",
    "DM": "Dominica",
    "DO": "Dominican Republic",
    "DZ": "Algeria",
    "EC": "Ecuador",
    "EE": "Estonia",
    "EG": "Egypt",
    "ER": "Eritrea",
    "ES": "Spain",
    "ET": "Ethiopia",
    "FI": "Finland",
    "FM": "Micronesia",
    "FR": "France",
    "GA": "Gabon",
    "GB": "United Kingdom",
    "GD": "Grenada",
    "GE": "Georgia",
    "GH": "Ghana",
    "GM": "Gambia",
    "GN": "Guinea",
    "GQ": "Equatorial Guinea",
    "GR": "Greece",
    "GT": "Guatemala",
    "GW": "Guinea-Bissau",
    "GY": "Guyana",
    "HK": "Hong Kong",
    "HN": "Honduras",
    "HR": "Croatia",
    "HT": "Haiti",
    "HU": "Hungary",
    "ID": "Indonesia",
    "IE": "Ireland",
    "IL": "Israel",
    "IN": "India",
    "IQ": "Iraq",
    "IR": "Iran",
    "IS": "Iceland",
    "IT": "Italy",
    "JM": "Jamaica",
    "JO": "Jordan",
    "JP": "Japan",
    "KE": "Kenya",
    "KG": "Kyrgyzstan",
    "KH": "Cambodia",
    "KI": "Kiribati",
    "KM": "Comoros",
    "KN": "Saint Kitts and Nevis",
    "KP": "North Korea",
    "KR": "South Korea",
    "KW": "Kuwait",
    "KZ": "Kazakhstan",
    "LA": "Laos",
    "LB": "Lebanon",
    "LC": "Saint Lucia",
    "LK": "Sri Lanka",
    "LR": "Liberia",
    "LS": "Lesotho",
    "LT": "Lithuania",
    "LU": "Luxembourg",
    "LV": "Latvia",
    "LY": "Libya",
    "MA": "Morocco",
    "MC": "Monaco",
    "MD": "Moldova",
    "ME": "Montenegro",
    "MG": "Madagascar",
    "MH": "Marshall Islands",
    "MK": "North Macedonia",
    "ML": "Mali",
    "MM": "Myanmar",
    "MN": "Mongolia",
    "MO": "Macao",
    "MR": "Mauritania",
    "MT": "Malta",
    "MU": "Mauritius",
    "MV": "Maldives",
    "MW": "Malawi",
    "MX": "Mexico",
    "MY": "Malaysia",
    "MZ": "Mozambique",
    "NA": "Namibia",
    "NE": "Niger",
    "NG": "Nigeria",
    "NI": "Nicaragua",
    "NL": "Netherlands",
    "NO": "Norway",
    "NP": "Nepal",
    "NR": "Nauru",
    "NU": "Niue",
    "NZ": "New Zealand",
    "OM": "Oman",
    "PA": "Panama",
    "PE": "Peru",
    "PG": "Papua New Guinea",
    "PH": "Philippines",
    "PK": "Pakistan",
    "PL": "Poland",
    "PS": "Palestine",
    "PT": "Portugal",
    "PW": "Palau",
    "PY": "Paraguay",
    "QA": "Qatar",
    "RO": "Romania",
    "RS": "Serbia",
    "RU": "Russia",
    "RW": "Rwanda",
    "SA": "Saudi Arabia",
    "SB": "Solomon Islands",
    "SC": "Seychelles",
    "SD": "Sudan",
    "SE": "Sweden",
    "SG": "Singapore",
    "SI": "Slovenia",
    "SK": "Slovakia",
    "SL": "Sierra Leone",
    "SM": "San Marino",
    "SN": "Senegal",
    "SO": "Somalia",
    "SR": "Suriname",
    "SS": "South Sudan",
    "ST": "Sao Tome and Principe",
    "SV": "El Salvador",
    "SY": "Syria",
    "TD": "Chad",
    "TG": "Togo",
    "TH": "Thailand",
    "TJ": "Tajikistan",
    "TL": "Timor-Leste",
    "TM": "Turkmenistan",
    "TN": "Tunisia",
    "TO": "Tonga",
    "TR": "Turkey",
    "TT": "Trinidad and Tobago",
    "TV": "Tuvalu",
    "TZ": "Tanzania",
    "UA": "Ukraine",
    "UG": "Uganda",
    "US": "USA",
    "UY": "Uruguay",
    "UZ": "Uzbekistan",
    "VA": "Vatican",
    "VC": "Saint Vincent and the Grenadines",
    "VE": "Venezuela",
    "VN": "Vietnam",
    "VU": "Vanuatu",
    "WS": "Samoa",
    "YE": "Yemen",
    "ZA": "South Africa",
    "ZM": "Zambia",
    "ZW": "Zimbabwe",
}

# Places whose stations hold a licence of another country's regulator and use
# its band plan. Other territories have their own rules or, like Guadeloupe
# and Guam, lie in another ITU region than the mother country.
LICENSED_BY = {"PR": "US", "VI": "US", "GG": "GB", "IM": "GB", "JE": "GB"}


def _codes(text: str) -> frozenset[str]:
    return frozenset(text.split())


# ITU regions 2 and 3 by ISO code (Radio Regulations 5.2 to 5.9); every other
# country is in Region 1. sdrdsp/propagation/countrybands.py has the same two
# lists, because neither package imports the other: a test compares them.
REGION_2 = _codes(
    "AG AI AR AW BB BL BM BO BQ BR BS BZ CA CL CO CR CU CW DM DO EC FK GD GF GL GP GS GT GY HN "
    "HT JM KN KY LC MF MQ MS MX NI PA PE PM PR PY SR SV SX TC TT UM US UY VC VE VG VI"
)
REGION_3 = _codes(
    "AF AS AU BD BN BT CC CK CN CX FJ FM GU HK HM ID IN IO IR JP KH KI KP KR LA LK MH MM MO MP "
    "MV MY NC NF NP NR NU NZ PF PG PH PK PN PW SB SG TF TH TK TL TO TV TW VN VU WF WS"
)

_LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"


def _series(text: str = SERIES) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.split("\n"):
        iso, _, spans = line.partition(":")
        for span in spans.split():
            first, _, last = span.partition("-")
            if not last:
                keys = [first]
            else:
                a, b = _LETTERS.index(first[1]), _LETTERS.index(last[1])
                keys = [first[0] + c for c in _LETTERS[a : b + 1]]
            for key in keys:
                if key in out:
                    raise ValueError(f"call sign series {key} is listed twice")
                out[key] = iso
    return out


def _areas(text: str = _AREAS) -> dict[str, tuple[str, str]]:
    out: dict[str, tuple[str, str]] = {}
    for line in text.strip().split("\n"):
        prefix, iso, name = line.split(" ", 2)
        for key in [c + prefix[1:] for c in "AKNW"] if prefix[0] == "?" else [prefix]:
            out[key] = (iso, name)
    return out


_BY_SERIES = _series()
AREAS = _areas()
# Every ISO code this table knows, and a few islands without a prefix of their own.
KNOWN = frozenset(
    {*NAMES, *(iso for iso, _ in AREAS.values()), *REGION_2, *REGION_3, "AX", "BV", "EH"}
)


def lookup(call: str) -> tuple[str, str] | None:
    """(ISO code, name) for a call or a prefix; None when the start is no country's."""
    call = call.upper()
    for n in range(min(len(call), 4), 0, -1):
        if hit := AREAS.get(call[:n]):
            return hit
        if iso := _BY_SERIES.get(call[:n]):
            return iso, NAMES[iso]
    return None


def itu_region(iso: str) -> int | None:
    """1, 2 or 3; None for a code that is no country's."""
    iso = iso.upper()
    if iso not in KNOWN:
        return None
    return 2 if iso in REGION_2 else 3 if iso in REGION_3 else 1
