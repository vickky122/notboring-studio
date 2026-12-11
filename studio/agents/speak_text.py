"""Spoken-text normaliser (T-050): the text handed to the voice engine, nothing else.

    spoken(text, lang) -> str

Captions, headlines and script.json keep the Writer's digits (film rule 7); only
studio.agents.voice passes a line through spoken() on its way to provider.synth().

Why: Kokoro's Hindi front end (espeak) reads "1,000" as "एक, शून्य शून्य शून्य", drops "₹",
and reads "2.5" as "दो पाँच"; the English front end reads "₹50,000" as "rupee fifty, zero zero
zero", "Rs 20" as "R S twenty", "2-5 days" as "two five days" and "7:05" as "seven zero five".

Hindi ("hi"): every number becomes Hindi words in Devanagari.
  1 -> एक, 999 -> नौ सौ निन्यानवे, 1,000 -> एक हज़ार, 1,00,000 -> एक लाख, 2016 -> दो हज़ार सोलह,
  1947 -> उन्नीस सौ सैंतालीस (a bare 4-digit 1100-1999 is read in hundreds, as years and prices are),
  2.5 -> दो दशमलव पाँच, 20% -> बीस प्रतिशत, ₹1,000 -> एक हज़ार रुपये, ₹1 -> एक रुपया,
  ₹2.5 लाख -> दो दशमलव पाँच लाख रुपये, ₹1.50 -> एक रुपया पचास पैसे, 2-5 दिन -> दो से पाँच दिन,
  10-20% -> दस से बीस प्रतिशत, 6 बजे -> छह बजे, 10:14 -> दस बजकर चौदह मिनट, 10:14 बजे -> दस चौदह बजे,
  7:05 बजे -> सात बजकर पाँच मिनट. A bare run of 10+ digits (a phone number) is read digit by digit;
  dates and digit chains (2024-12-05, 1-800-555-0199) are left as written.
  0-99 come from a hand-checked table (Hindi two-digit numbers are irregular), then
  सौ, हज़ार, लाख, करोड़. Numbers glued to Latin letters (5G, T20) are left alone.
English ("en"): only what Kokoro was heard to misread (see the T-050 log) is rewritten, and only in a
form that is certain (a live prompt can hold phone numbers, model numbers, scores, dates, URLs):
  ₹50,000 -> fifty thousand rupees, ₹1 -> one rupee, ₹1,00,000 -> one lakh rupees,
  ₹12.50 -> twelve rupees fifty paise, ₹2.5 lakh -> two point five lakh rupees, Rs 20 -> twenty rupees,
  ₹5,000-₹6,000 -> five thousand to six thousand rupees, ₹20/- -> twenty rupees,
  2-5 days -> 2 to 5 days (1-3 digits each side, rising, a unit or % after; "555-1234", "737-800" stay),
  at 7:05 / 7:05 am -> 7 oh 5, at 10:00 -> 10 o'clock, 10:00 PM -> 10 PM (after "at" etc. or before am/pm only),
  5 km / kg / ml -> 5 kilometers / kilograms / milliliters (1 kg -> 1 kilogram; "60 km/h" stays),
  a bare 10-11 digit run -> digit by digit.
  Plain numbers, years, 1%, 10:14 PM, WL 12, PNR, UPI, ETA and 5 GB are read correctly and stay as written.
Any other language is returned unchanged. spoken() never raises: on any error the text is returned as is.
"""
from __future__ import annotations

import re

# ------------------------------------------------------------------ Hindi words

# 0-99, hand-checked one by one (standard Hindi spellings).
HI_0_99 = (
    "शून्य", "एक", "दो", "तीन", "चार", "पाँच", "छह", "सात", "आठ", "नौ",
    "दस", "ग्यारह", "बारह", "तेरह", "चौदह", "पंद्रह", "सोलह", "सत्रह", "अठारह", "उन्नीस",
    "बीस", "इक्कीस", "बाईस", "तेईस", "चौबीस", "पच्चीस", "छब्बीस", "सत्ताईस", "अट्ठाईस", "उनतीस",
    "तीस", "इकतीस", "बत्तीस", "तैंतीस", "चौंतीस", "पैंतीस", "छत्तीस", "सैंतीस", "अड़तीस", "उनतालीस",
    "चालीस", "इकतालीस", "बयालीस", "तैंतालीस", "चवालीस", "पैंतालीस", "छियालीस", "सैंतालीस", "अड़तालीस", "उनचास",
    "पचास", "इक्यावन", "बावन", "तिरपन", "चौवन", "पचपन", "छप्पन", "सत्तावन", "अट्ठावन", "उनसठ",
    "साठ", "इकसठ", "बासठ", "तिरसठ", "चौंसठ", "पैंसठ", "छियासठ", "सड़सठ", "अड़सठ", "उनहत्तर",
    "सत्तर", "इकहत्तर", "बहत्तर", "तिहत्तर", "चौहत्तर", "पचहत्तर", "छिहत्तर", "सतहत्तर", "अठहत्तर", "उनासी",
    "अस्सी", "इक्यासी", "बयासी", "तिरासी", "चौरासी", "पचासी", "छियासी", "सत्तासी", "अट्ठासी", "नवासी",
    "नब्बे", "इक्यानवे", "बानवे", "तिरानवे", "चौरानवे", "पचानवे", "छियानवे", "सत्तानवे", "अट्ठानवे", "निन्यानवे",
)
HI_HUNDRED, HI_THOUSAND, HI_LAKH, HI_CRORE = "सौ", "हज़ार", "लाख", "करोड़"
HI_POINT, HI_PERCENT, HI_TO = "दशमलव", "प्रतिशत", "से"
HI_RUPEE_ONE, HI_RUPEE_MANY = "रुपया", "रुपये"
MAX_DIGITS = 12                      # longer runs are read digit by digit
PHONE_DIGITS = 10                    # so is a bare run of 10+ digits with no commas (a phone number)

_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")


def hindi_number(n: int) -> str:
    """Cardinal n >= 0 in Hindi words with Indian grouping: 100000 -> एक लाख, 10000000 -> एक करोड़."""
    if n < 0:
        raise ValueError("hindi_number: n must be >= 0")
    if n < 100:
        return HI_0_99[n]
    parts: list[str] = []
    crore, n = divmod(n, 10_000_000)
    lakh, n = divmod(n, 100_000)
    thousand, n = divmod(n, 1000)
    hundred, rest = divmod(n, 100)
    if crore:
        parts += [hindi_number(crore), HI_CRORE]
    if lakh:
        parts += [HI_0_99[lakh], HI_LAKH]
    if thousand:
        parts += [HI_0_99[thousand], HI_THOUSAND]
    if hundred:
        parts += [HI_0_99[hundred], HI_HUNDRED]
    if rest:
        parts.append(HI_0_99[rest])
    return " ".join(parts)


def _digit_by_digit(raw: str) -> bool:
    """Ids, not amounts: a leading zero, a bare run of 10+ digits (phone numbers), or anything over 12."""
    digits = raw.replace(",", "")
    return (len(digits) > MAX_DIGITS or (len(digits) > 2 and digits[0] == "0")
            or ("," not in raw and len(digits) >= PHONE_DIGITS))


def hindi_digits(digits: str) -> str:
    """Digit by digit: "05" -> शून्य पाँच."""
    return " ".join(HI_0_99[int(d)] for d in digits)


def _hi_int(raw: str, *, hundreds_style: bool = False) -> str:
    """An integer as written ("1,000", "2016", "007") -> words."""
    digits = raw.replace(",", "")
    if _digit_by_digit(raw):
        return hindi_digits(digits)
    n = int(digits)
    if hundreds_style and "," not in raw and len(digits) == 4 and 1100 <= n <= 1999 and n % 100 != 0:
        return f"{HI_0_99[n // 100]} {HI_HUNDRED} {HI_0_99[n % 100]}"      # 1947 -> उन्नीस सौ सैंतालीस
    if hundreds_style and "," not in raw and len(digits) == 4 and 1100 <= n <= 1999:
        return f"{HI_0_99[n // 100]} {HI_HUNDRED}"                          # 1500 -> पंद्रह सौ
    return hindi_number(n)


def _hi_num(raw: str, frac: str | None, *, hundreds_style: bool = False) -> str:
    whole = _hi_int(raw, hundreds_style=hundreds_style and not frac)
    return f"{whole} {HI_POINT} {hindi_digits(frac)}" if frac else whole


# a number as written: Indian (1,00,000) or western (100,000) grouping, or bare digits
_INT = r"\d{1,3}(?:,\d{2,3})*,\d{3}|\d+"
_NUM = rf"(?P<int>{_INT})(?:\.(?P<frac>\d+))?"
_L = r"(?<![A-Za-z0-9.,])"           # not glued to a Latin letter / another number on the left
_R = r"(?![A-Za-z0-9])(?!,\d)(?!\.\d)"
_HI_SCALE = r"हज़ार|हजार|लाख|करोड़|करोड|अरब"

_HI_RULES = re.compile(
    "|".join((
        # dates and other digit chains (2024-12-05, 3-4-1990, 1-800-555-0199) are left exactly as written
        r"(?P<keep>(?<![A-Za-z0-9])\d+(?:[-–]\d+){2,}(?![A-Za-z0-9]))",
        # ₹1,000 / Rs 20 / रु. 20, optionally followed by a scale word (₹2.5 लाख)
        # ("रु" only as its own word: "गुरु 5 दिन" is not money)
        rf"(?P<cur>(?:₹|(?<![A-Za-z])Rs\.?|(?<![ऀ-ॿ])रु\.?)\s*{_NUM}{_R}(?:/-)?"
        rf"(?:\s*(?P<scale>{_HI_SCALE})(?![ऀ-ॿ]))?(?P<has_unit>\s*रुप)?)",
        # 10:14
        rf"(?P<time>{_L}(?P<h>[01]?\d|2[0-3]):(?P<m>[0-5]\d)(?![\d:A-Za-z])(?P<baje>\s*बजे)?)",
        # 20%
        rf"(?P<pct>{_L}{_NUM.replace('<int>', '<pint>').replace('<frac>', '<pfrac>')}\s*%)",
        # 2-5 दिन
        rf"(?P<rng>{_L}(?<![-–/])(?P<a>\d{{1,3}})[-–](?P<b>\d{{1,3}}){_R}(?![-–/])(?P<rpct>\s*%)?)",
        # any other number
        rf"(?P<num>{_L}{_NUM.replace('<int>', '<nint>').replace('<frac>', '<nfrac>')}{_R})",
    )))


def _hi_sub(m: re.Match) -> str:
    g = m.groupdict()
    if g["keep"]:
        return g["keep"]
    if g["cur"]:
        if g["frac"] and len(g["frac"]) == 2 and not g["scale"] and not g["has_unit"]:      # ₹1.50
            rupees = int(g["int"].replace(",", ""))
            out = f"{_hi_int(g['int'])} {HI_RUPEE_ONE if rupees == 1 else HI_RUPEE_MANY}"
            return out + (f" {HI_0_99[int(g['frac'])]} पैसे" if int(g["frac"]) else "")
        words = _hi_num(g["int"], g["frac"])
        if g["scale"]:
            return f"{words} {g['scale']} {HI_RUPEE_MANY}" if not g["has_unit"] else f"{words} {g['scale']} रुप"
        if g["has_unit"]:                                   # "₹1,000 रुपये": the line already says the unit
            return f"{words} रुप"
        one = not g["frac"] and int(g["int"].replace(",", "")) == 1
        return f"{words} {HI_RUPEE_ONE if one else HI_RUPEE_MANY}"
    if g["time"]:
        h, mnt = HI_0_99[int(g["h"])], int(g["m"])
        if g["baje"] and mnt >= 10:                         # "10:14 बजे" -> दस चौदह बजे
            return f"{h} {HI_0_99[mnt]} बजे"                 # ("7:05 बजे" -> सात बजकर पाँच मिनट, below)
        return f"{h} बजे" if mnt == 0 else f"{h} बजकर {HI_0_99[mnt]} मिनट"
    if g["pct"]:
        return f"{_hi_num(g['pint'], g['pfrac'])} {HI_PERCENT}"
    if g["rng"]:
        a, b = _hi_int(g["a"]), _hi_int(g["b"])
        pct = f" {HI_PERCENT}" if g["rpct"] else ""
        if int(g["a"]) >= int(g["b"]):                      # 5-0, 80-20: not a range; say both numbers
            return f"{a}-{b}{pct}"
        return f"{a} {HI_TO} {b}{pct}"
    return _hi_num(g["nint"], g["nfrac"], hundreds_style=True)


def spoken_hi(text: str) -> str:
    return _HI_RULES.sub(_hi_sub, text.translate(_DEVANAGARI_DIGITS))


# ------------------------------------------------------------------ English words

_EN_ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
            "fifteen sixteen seventeen eighteen nineteen").split()
_EN_TENS = "zero ten twenty thirty forty fifty sixty seventy eighty ninety".split()


def _en_below_1000(n: int) -> str:
    parts = []
    if n >= 100:
        parts.append(f"{_EN_ONES[n // 100]} hundred")
        n %= 100
    if n >= 20:
        parts.append(_EN_TENS[n // 10] + (f"-{_EN_ONES[n % 10]}" if n % 10 else ""))
    elif n or not parts:
        parts.append(_EN_ONES[n])
    return " ".join(parts)


def english_number(n: int, *, indian: bool = False) -> str:
    """Cardinal n >= 0 in English words. indian=True groups as lakh / crore (1,00,000 -> one lakh)."""
    if n < 0:
        raise ValueError("english_number: n must be >= 0")
    if n < 1000:
        return _en_below_1000(n)
    parts: list[str] = []
    if indian:
        crore, n = divmod(n, 10_000_000)
        lakh, n = divmod(n, 100_000)
        thousand, n = divmod(n, 1000)
        if crore:
            parts.append(f"{english_number(crore, indian=True)} crore")
        if lakh:
            parts.append(f"{_en_below_1000(lakh)} lakh")
        if thousand:
            parts.append(f"{_en_below_1000(thousand)} thousand")
    else:
        for value, name in ((10 ** 12, "trillion"), (10 ** 9, "billion"), (10 ** 6, "million"), (1000, "thousand")):
            q, n = divmod(n, value)
            if q:
                parts.append(f"{english_number(q)} {name}")
    if n:
        parts.append(_en_below_1000(n))
    return " ".join(parts)


def _en_digits(digits: str) -> str:
    return " ".join(_EN_ONES[int(d)] for d in digits)


def _en_int(raw: str) -> str:
    digits = raw.replace(",", "")
    if len(digits) > MAX_DIGITS or (len(digits) > 1 and digits[0] == "0"):
        return _en_digits(digits)
    indian = bool(re.fullmatch(r"\d{1,2}(?:,\d{2})+,\d{3}", raw))          # 1,00,000 / 12,50,000
    return english_number(int(digits), indian=indian)


_EN_SCALE = r"lakhs?|crores?|thousand|million|billion"
_EN_SYM = r"(?:₹|(?<![A-Za-z])(?:Rs\.?|INR)(?![A-Za-z]))"
_EN_TAIL = rf"(?:/-)?(?:\s*(?P<scale>{_EN_SCALE})\b)?(?P<has_unit>\s*rupees?\b)?"
_EN_CUR = re.compile(rf"{_EN_SYM}\s*{_NUM}{_R}(?![-–]\d){_EN_TAIL}", re.IGNORECASE)
# ₹5,000-₹6,000 / ₹5-10
_EN_CUR_RANGE = re.compile(
    rf"{_EN_SYM}\s*(?P<a>{_INT})(?:\.(?P<af>\d+))?\s?[-–]\s?(?:{_EN_SYM}\s*)?(?P<b>{_INT})(?:\.(?P<bf>\d+))?"
    rf"{_R}(?![-–]){_EN_TAIL}", re.IGNORECASE)
# A range is rewritten only in its strict form: 1-3 digits on both sides, rising, followed by a unit or a
# counted noun ("2-5 days", "10-15%"). Phone numbers, model numbers, scores, dates, ids stay as written.
_EN_RANGE_UNITS = (
    r"days?|hours?|hrs?|minutes?|mins?|seconds?|secs?|weeks?|months?|years?|yrs?|people|persons?|times|"
    r"km|kg|ml|kilometers?|kilometres?|kilograms?|kilos?|meters?|metres?|miles?|inches|feet|steps|degrees|"
    r"rupees|lakhs?|crores?|thousand|million|billion|percent|points|pages|items|pieces|cups|users|customers|"
    r"students|kids")
_EN_RANGE = re.compile(
    rf"(?<![\w#.,/:$₹+–-])(?P<a>\d{{1,3}})[-–](?P<b>\d{{1,3}})(?=\s?%|\s?(?:{_EN_RANGE_UNITS})\b)", re.IGNORECASE)
_EN_RANGE_STOP = re.compile(r"(?:call|dial|tel|phone|iso|isbn|model|item|no|number|room|gate|flight|route|pin|code)"
                            r"[.:]?\s*$", re.IGNORECASE)
# H:0M is rewritten only when it is surely a clock time: after "at" (and the like) or before am/pm;
# never inside a range (10:05-10:30) or a longer h:mm:ss.
_EN_TIME = re.compile(r"(?<![\w:.–-])([01]?\d|2[0-3]):(0\d)(?![\d:–-])(?P<ampm>\s*[AaPp]\.?[Mm]\b(?![–-]))?(?![–-])")
_EN_TIME_LEAD = re.compile(r"\b(?:at|by|until|till|around|before|after|since)\s+$", re.IGNORECASE)
_EN_UNITS = {"km": "kilometer", "kg": "kilogram", "ml": "milliliter"}       # Kokoro spells these out ("K M")
_EN_UNIT = re.compile(rf"(?<![\w.,/–-])(?P<n>(?:{_INT})(?:\.\d+)?)\s?(?P<u>km|kg|ml)\b(?![/–-])")
_EN_PHONE = re.compile(r"(?<![\w.,/:#$₹+–-])\d{10,11}(?![\w/:–-])(?![.,]\d)")


def _en_amount(raw: str, frac: str | None) -> str:
    whole = _en_int(raw)
    return f"{whole} point {_en_digits(frac)}" if frac else whole


def _en_cur_sub(m: re.Match) -> str:
    g = m.groupdict()
    whole, frac = _en_int(g["int"]), g["frac"]
    unit = "" if g["has_unit"] else " rupees"
    tail = g["has_unit"] or ""
    if g["scale"]:
        return f"{_en_amount(g['int'], frac)} {g['scale']}{unit}{tail}"
    if frac and len(frac) == 2 and not g["has_unit"]:                         # ₹12.50
        rupees = "rupee" if int(g["int"].replace(",", "")) == 1 else "rupees"
        paise = int(frac)
        return f"{whole} {rupees}" + (f" {english_number(paise)} paise" if paise else "")
    if frac:
        return f"{whole} point {_en_digits(frac)}{unit}{tail}"
    if not g["has_unit"] and int(g["int"].replace(",", "")) == 1:
        return f"{whole} rupee"
    return f"{whole}{unit}{tail}"


def _en_cur_range_sub(m: re.Match) -> str:
    g = m.groupdict()
    scale = f" {g['scale']}" if g["scale"] else ""
    unit = g["has_unit"] or " rupees"
    return f"{_en_amount(g['a'], g['af'])} to {_en_amount(g['b'], g['bf'])}{scale}{unit}"


def _en_time_sub(m: re.Match) -> str:
    h, mnt, ampm = int(m.group(1)), int(m.group(2)), m.group("ampm") or ""
    if not ampm and not _EN_TIME_LEAD.search(m.string[:m.start()]):
        return m.group(0)
    if mnt == 0:
        return f"{h}{ampm}" if ampm else f"{h} o'clock"
    return f"{h} oh {mnt}{ampm}"


def _en_range_sub(m: re.Match) -> str:
    if int(m.group("a")) >= int(m.group("b")) or _EN_RANGE_STOP.search(m.string[:m.start()]):
        return m.group(0)
    return f"{m.group('a')} to {m.group('b')}"


def _en_unit_sub(m: re.Match) -> str:
    word = _EN_UNITS[m.group("u")]
    return f"{m.group('n')} {word}" + ("" if m.group("n") == "1" else "s")


def spoken_en(text: str) -> str:
    """Only patterns that are certain are rewritten; everything else passes through unchanged
    (a live prompt can contain anything: phone numbers, model numbers, scores, dates, URLs)."""
    text = _EN_CUR_RANGE.sub(_en_cur_range_sub, text)
    text = _EN_CUR.sub(_en_cur_sub, text)
    text = _EN_TIME.sub(_en_time_sub, text)
    text = _EN_RANGE.sub(_en_range_sub, text)
    text = _EN_UNIT.sub(_en_unit_sub, text)
    return _EN_PHONE.sub(lambda m: _en_digits(m.group(0)), text)


# ------------------------------------------------------------------ English, every number as words (T-063)
# For engines that read digits one by one (Chatterbox: "11" -> "one one"). Kokoro does not need this,
# so spoken() does not call it; the myvoice provider does, for English lines only.

_EN_ORD_LAST = {"one": "first", "two": "second", "three": "third", "five": "fifth", "eight": "eighth",
                "nine": "ninth", "twelve": "twelfth"}
_EN_COUNTED = re.compile(rf"\s*(?:{_EN_RANGE_UNITS}|dollars?|views|likes|votes|seats|rooms|tickets|orders|refunds|"
                         r"films|calls|emails|messages|lines|words|rows|shots|frames)\b", re.IGNORECASE)


def _plain(words: str) -> str:
    return words.replace("-", " ")           # "twenty-one" -> "twenty one": no hyphen for the engine to trip on


def _en_words(raw: str) -> str:
    return _plain(_en_int(raw))


def _en_ordinal(n: int) -> str:
    words = _plain(english_number(n)).split()
    last = words[-1]
    words[-1] = _EN_ORD_LAST.get(last) or (last[:-1] + "ieth" if last.endswith("y") else last + "th")
    return " ".join(words)


def _en_year(n: int) -> str:
    """1947 -> nineteen forty seven, 1905 -> nineteen oh five, 1900 -> nineteen hundred, 2016 -> twenty sixteen."""
    if 2000 <= n <= 2009:
        return _plain(english_number(n))
    hi, lo = divmod(n, 100)
    head = _plain(_en_below_1000(hi))
    if lo == 0:
        return f"{head} hundred"
    return f"{head} oh {_EN_ONES[lo]}" if lo < 10 else f"{head} {_plain(_en_below_1000(lo))}"


_NW_L = r"(?<![A-Za-z0-9.,#/:_@-])(?<!–)"
_NW_RULES = re.compile(
    "|".join((
        # phone numbers written in groups: +91 98765 43210, 98765 43210 -> digit by digit
        r"(?P<phone>(?<![\w.,])(?:\+\d{1,3}[ -])?\d{5}[ -]?\d{5}(?![\w]))",
        # left exactly as written: dates, ids and other digit chains (2024-12-05, 1.2.3, 10:14:05, 737-800, 24/7, #4)
        r"(?P<keep>(?<![A-Za-z0-9])\d+(?:[-–/.:]\d+){2,}(?![A-Za-z0-9])"
        r"|(?<![A-Za-z0-9.,])\d+(?:\.\d+)?[-–/]\d+(?:\.\d+)?(?![A-Za-z0-9])"
        r"|#\d+)",
        # 1st, 2nd, 23rd
        rf"(?P<ord>{_NW_L}(?P<on>\d{{1,3}})(?:st|nd|rd|th)\b)",
        # 4:12 AM, 10:00, 7:05
        rf"(?P<time>{_NW_L}(?P<h>[01]?\d|2[0-3]):(?P<m>[0-5]\d)(?![\d:A-Za-z])(?P<ampm>\s*[AaPp]\.?[Mm]\b\.?)?)",
        # 1990s
        rf"(?P<decade>{_NW_L}(?P<dy>1[1-9]|20)(?P<dt>[1-9])0s\b)",
        # $5, $1,200.50
        rf"(?P<usd>(?<![A-Za-z0-9])\$\s?(?P<uint>{_INT})(?:\.(?P<ufrac>\d+))?{_R})",
        # any other number, with an optional % sign
        rf"(?P<num>{_NW_L}(?P<nint>{_INT})(?:\.(?P<nfrac>\d+))?{_R}(?P<pct>\s?%)?)",
    )))


def _nw_sub(m: re.Match) -> str:
    g = m.groupdict()
    if g["phone"]:
        return _en_digits(re.sub(r"\D", "", g["phone"]))
    if g["keep"]:
        return g["keep"]
    if g["ord"]:
        return _en_ordinal(int(g["on"]))
    if g["time"]:
        h, mnt = _plain(english_number(int(g["h"]))), int(g["m"])
        ampm = (" " + re.sub(r"[.\s]", "", g["ampm"]).upper()) if g["ampm"] else ""
        if mnt == 0:
            return f"{h}{ampm}" if ampm else f"{h} o'clock"
        return f"{h} {'oh ' + _EN_ONES[mnt] if mnt < 10 else _plain(_en_below_1000(mnt))}{ampm}"
    if g["decade"]:
        tens = _EN_TENS[int(g["dt"])]
        return f"{_plain(_en_below_1000(int(g['dy'])))} {tens[:-1]}ies"
    if g["usd"]:
        words = _en_words(g["uint"]) + (f" point {_en_digits(g['ufrac'])}" if g["ufrac"] else "")
        return f"{words} {'dollar' if g['uint'] == '1' and not g['ufrac'] else 'dollars'}"
    raw, frac = g["nint"], g["nfrac"]
    if frac:
        words = f"{_en_words(raw)} point {_en_digits(frac)}"
    elif (len(raw) == 4 and raw[0] != "0" and 1100 <= int(raw) <= 2099 and not g["pct"]
          and not _EN_COUNTED.match(m.string, m.end())):
        words = _en_year(int(raw))                         # a bare 4-digit number in this band is read as a year
    else:
        words = _en_words(raw)
    return words + (" percent" if g["pct"] else "")


def number_words_en(text: str) -> str:
    """English text with every standalone number written as words, for an engine that reads digits one
    by one. Runs spoken_en() first (rupees, ranges, units), then: 11 -> eleven, 9001 -> nine thousand one,
    1,00,000 -> one lakh, 2.5 -> two point five, 20% -> twenty percent, 4:12 AM -> four twelve AM,
    10:00 -> ten o'clock, 7 PM -> seven PM, 2016 -> twenty sixteen (1500 steps -> one thousand five hundred
    steps), 1st -> first, $5 -> five dollars. Left as written: numbers glued to letters (5G, T20, A320),
    digit chains (2024-12-05, 1.2.3, 737-800, 24/7), #4. Never raises; text without digits is returned as is."""
    if not any(c.isdigit() for c in text):
        return text
    try:
        return _NW_RULES.sub(_nw_sub, spoken_en(text))
    except Exception:  # noqa: BLE001 - never stop the Voice step
        return text


# ------------------------------------------------------------------ entry point

def spoken(text: str, lang: str) -> str:
    """The text the voice engine should read for `text` in language `lang` ("hi" | "en" | other).
    Never raises; a line with nothing to rewrite comes back identical (so its cache key is unchanged)."""
    try:
        if lang == "hi":
            return spoken_hi(text)
        if lang == "en":
            return spoken_en(text)
    except Exception:  # noqa: BLE001 - a normaliser bug must never stop the Voice step
        return text
    return text
