"""Spoken-text normaliser (T-050): Hindi number words, rupees, percent, decimals, times; the English
cases Kokoro misreads. Pure string tests, no engine."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from studio.agents import speak_text as st  # noqa: E402
from studio.agents.speak_text import hindi_number, spoken  # noqa: E402

# An independent copy of 0-100, typed out separately from the module's table, so a typo in either shows.
HINDI_0_100 = """
0 शून्य|1 एक|2 दो|3 तीन|4 चार|5 पाँच|6 छह|7 सात|8 आठ|9 नौ|10 दस
11 ग्यारह|12 बारह|13 तेरह|14 चौदह|15 पंद्रह|16 सोलह|17 सत्रह|18 अठारह|19 उन्नीस|20 बीस
21 इक्कीस|22 बाईस|23 तेईस|24 चौबीस|25 पच्चीस|26 छब्बीस|27 सत्ताईस|28 अट्ठाईस|29 उनतीस|30 तीस
31 इकतीस|32 बत्तीस|33 तैंतीस|34 चौंतीस|35 पैंतीस|36 छत्तीस|37 सैंतीस|38 अड़तीस|39 उनतालीस|40 चालीस
41 इकतालीस|42 बयालीस|43 तैंतालीस|44 चवालीस|45 पैंतालीस|46 छियालीस|47 सैंतालीस|48 अड़तालीस|49 उनचास|50 पचास
51 इक्यावन|52 बावन|53 तिरपन|54 चौवन|55 पचपन|56 छप्पन|57 सत्तावन|58 अट्ठावन|59 उनसठ|60 साठ
61 इकसठ|62 बासठ|63 तिरसठ|64 चौंसठ|65 पैंसठ|66 छियासठ|67 सड़सठ|68 अड़सठ|69 उनहत्तर|70 सत्तर
71 इकहत्तर|72 बहत्तर|73 तिहत्तर|74 चौहत्तर|75 पचहत्तर|76 छिहत्तर|77 सतहत्तर|78 अठहत्तर|79 उनासी|80 अस्सी
81 इक्यासी|82 बयासी|83 तिरासी|84 चौरासी|85 पचासी|86 छियासी|87 सत्तासी|88 अट्ठासी|89 नवासी|90 नब्बे
91 इक्यानवे|92 बानवे|93 तिरानवे|94 चौरानवे|95 पचानवे|96 छियानवे|97 सत्तानवे|98 अट्ठानवे|99 निन्यानवे|100 एक सौ
"""
EXPECTED = {int(k): v for k, v in (item.split(" ", 1) for row in HINDI_0_100.split("\n") if row
                                   for item in row.split("|"))}


def test_hindi_table_0_to_100():
    assert sorted(EXPECTED) == list(range(101))
    assert len(st.HI_0_99) == 100 and len(set(st.HI_0_99)) == 100
    for n, word in EXPECTED.items():
        assert hindi_number(n) == word, n
        assert spoken(str(n), "hi") == word, n


def test_hindi_irregular_nines():
    # the "one less than the next ten" forms, and the two that break that pattern (89, 99)
    for n, word in {19: "उन्नीस", 29: "उनतीस", 39: "उनतालीस", 49: "उनचास", 59: "उनसठ", 69: "उनहत्तर",
                    79: "उनासी", 89: "नवासी", 99: "निन्यानवे"}.items():
        assert hindi_number(n) == word


@pytest.mark.parametrize("n,word", [
    (101, "एक सौ एक"), (110, "एक सौ दस"), (999, "नौ सौ निन्यानवे"), (1000, "एक हज़ार"),
    (1001, "एक हज़ार एक"), (2016, "दो हज़ार सोलह"), (2026, "दो हज़ार छब्बीस"), (10000, "दस हज़ार"),
    (99999, "निन्यानवे हज़ार नौ सौ निन्यानवे"), (100000, "एक लाख"), (125000, "एक लाख पच्चीस हज़ार"),
    (10000000, "एक करोड़"), (12345678, "एक करोड़ तेईस लाख पैंतालीस हज़ार छह सौ अठहत्तर"),
    (1000000000, "एक सौ करोड़"),
])
def test_hindi_big_numbers(n, word):
    assert hindi_number(n) == word


@pytest.mark.parametrize("text,want", [
    ("1", "एक"), ("6", "छह"), ("999", "नौ सौ निन्यानवे"),
    ("1,000", "एक हज़ार"), ("1000", "एक हज़ार"),
    ("1,00,000", "एक लाख"), ("100,000", "एक लाख"), ("1,00,00,000", "एक करोड़"),
    ("2016 में", "दो हज़ार सोलह में"), ("1947 में", "उन्नीस सौ सैंतालीस में"), ("1500 लोग", "पंद्रह सौ लोग"),
    ("1,500 लोग", "एक हज़ार पाँच सौ लोग"),
    ("2.5", "दो दशमलव पाँच"), ("0.25 किलो", "शून्य दशमलव दो पाँच किलो"),
    ("20%", "बीस प्रतिशत"), ("2.5%", "दो दशमलव पाँच प्रतिशत"), ("100 %", "एक सौ प्रतिशत"),
    ("₹1,000", "एक हज़ार रुपये"), ("₹1", "एक रुपया"), ("₹ 2", "दो रुपये"), ("₹1,00,000", "एक लाख रुपये"),
    ("Rs 20", "बीस रुपये"), ("Rs. 20", "बीस रुपये"), ("रु. 50", "पचास रुपये"),
    ("₹2.5 लाख", "दो दशमलव पाँच लाख रुपये"), ("₹5 करोड़ का", "पाँच करोड़ रुपये का"),
    ("₹1,000 रुपये", "एक हज़ार रुपये"),                       # the unit is not said twice
    ("6 बजे", "छह बजे"), ("10:14", "दस बजकर चौदह मिनट"), ("10:14 बजे", "दस चौदह बजे"),
    ("10:00", "दस बजे"), ("10:00 बजे", "दस बजे"), ("9:05", "नौ बजकर पाँच मिनट"),
    ("2-5 दिन", "दो से पाँच दिन"), ("2–5 दिन", "दो से पाँच दिन"),
    ("१,००० रुपये", "एक हज़ार रुपये"),                         # Devanagari digits
    ("007", "शून्य शून्य सात"), ("9876543210123", "नौ आठ सात छह पाँच चार तीन दो एक शून्य एक दो तीन"),
    ("5G फ़ोन", "5G फ़ोन"),                                    # glued to Latin letters: left alone
    ("कोई संख्या नहीं।", "कोई संख्या नहीं।"),
])
def test_hindi_spoken(text, want):
    assert spoken(text, "hi") == want


def test_hindi_punctuation_around_numbers_is_kept():
    assert spoken("दिन 1,000। मेरा अँगूठा", "hi") == "दिन एक हज़ार। मेरा अँगूठा"
    assert spoken("मैंने तय किया: दिन 1,000 की सुबह, बैंक में शिकायत।", "hi") == \
        "मैंने तय किया: दिन एक हज़ार की सुबह, बैंक में शिकायत।"
    assert spoken("6, 7 और 8.", "hi") == "छह, सात और आठ."
    assert spoken("(20%)", "hi") == "(बीस प्रतिशत)"


def test_hindi_story_has_no_digits_left_for_the_voice():
    script = json.loads((ROOT / "samples/stories/story_hi_1.json").read_text(encoding="utf-8"))
    with_digits = 0
    for line in script["lines"]:
        out = spoken(line["text"], "hi")
        assert not any(ch.isdigit() for ch in out), out
        assert "₹" not in out
        with_digits += any(ch.isdigit() for ch in line["text"])
        if not any(ch.isdigit() for ch in line["text"]):
            assert out == line["text"]          # untouched lines keep their cache key
    assert with_digits == 8
    by_id = {ln["id"]: spoken(ln["text"], "hi") for ln in script["lines"]}
    assert by_id[2].startswith("नौ सौ निन्यानवे दिन से।")
    assert by_id[8] == "आए पूरे एक हज़ार रुपये। और पहली बार, एक नोट।"
    assert by_id[9].startswith("लिखा था: दो हज़ार सोलह में")


@pytest.mark.parametrize("text,want", [
    # misread by Kokoro (T-050 log) -> rewritten
    ("He sent ₹50,000 by mistake.", "He sent fifty thousand rupees by mistake."),
    ("It costs ₹1 a day.", "It costs one rupee a day."),
    ("₹1,00,000", "one lakh rupees"), ("₹1,25,50,000", "one crore twenty-five lakh fifty thousand rupees"),
    ("₹100000", "one hundred thousand rupees"), ("₹999", "nine hundred ninety-nine rupees"),
    ("₹12.50", "twelve rupees fifty paise"), ("₹2.5 lakh", "two point five lakh rupees"),
    ("₹5 crore", "five crore rupees"), ("₹500 rupees", "five hundred rupees"),
    ("Rs 20", "twenty rupees"), ("Rs. 20 here", "twenty rupees here"), ("INR 500", "five hundred rupees"),
    ("Refunds take 2-5 days.", "Refunds take 2 to 5 days."), ("2–5 days", "2 to 5 days"),
    ("at 7:05 am", "at 7 oh 5 am"), ("at 10:00", "at 10 o'clock"), ("at 10:00 PM", "at 10 PM"),
    ("1.5 km away", "1.5 kilometers away"), ("5km", "5 kilometers"),
    ("5 kg and 250 ml", "5 kilograms and 250 milliliters"),
    # read correctly by Kokoro -> identical (cache key unchanged)
    ("Only 1% of people do this.", "Only 1% of people do this."),
    ("The message came at 10:14 PM.", "The message came at 10:14 PM."),
    ("My ticket says WL 12.", "My ticket says WL 12."),
    ("Check your PNR, pay with UPI, the ETA is 9 minutes.", "Check your PNR, pay with UPI, the ETA is 9 minutes."),
    ("You get 5 GB of data a day.", "You get 5 GB of data a day."),
    ("She saved 1,00,000 rupees in 2016.", "She saved 1,00,000 rupees in 2016."),
    ("On 2026-12-05, open 24/7, version 3-2-1.", "On 2026-12-05, open 24/7, version 3-2-1."),
    ("The cars drove off.", "The cars drove off."),
])
def test_english_spoken(text, want):
    assert spoken(text, "en") == want


def test_other_languages_and_bad_input_pass_through(monkeypatch):
    assert spoken("₹1,000 et 20%", "fr") == "₹1,000 et 20%"
    assert spoken("", "hi") == "" and spoken("", "en") == ""

    def boom(text):
        raise RuntimeError("bug")
    monkeypatch.setattr(st, "spoken_hi", boom)
    assert spoken("₹1,000", "hi") == "₹1,000"      # never raises: the Voice step goes on with the raw text


# ---------------------------------------------------------------- fix r1: the reviewer's whole list
# (expected values frozen from the reviewed behaviour; 'same' lists must pass through untouched)

REVIEW_EN_CHANGED = [
    ("The train leaves at 6:05 and arrives at 9:45.", "The train leaves at 6 oh 5 and arrives at 9:45."),
    ("The meeting is at 10:00 sharp.", "The meeting is at 10 o'clock sharp."),
    ("Dinner at 7:00 pm.", "Dinner at 7 pm."),
    ("At 12:00 a.m. the lights went out.", "At 12 a.m. the lights went out."),
    ("Rs 20 only.", "twenty rupees only."),
    ("He paid Rs. 500 at the door.", "He paid five hundred rupees at the door."),
    ("Costs 10-15% more.", "Costs 10 to 15% more."),
    ("Pay ₹0 today.", "Pay zero rupees today."),
    ("It cost ₹1,00,000 in total.", "It cost one lakh rupees in total."),
    ("Drive 5km to kmart.", "Drive 5 kilometers to kmart."),
    ("He weighs 70kg, runs 10 km, drinks 500 ml.", "He weighs 70 kilograms, runs 10 kilometers, drinks 500 milliliters."),
    ("She said \"it's 5-10 minutes\", didn't she?", "She said \"it's 5 to 10 minutes\", didn't she?"),
    ("Take 2-5 days, WL 12, PNR 456, UPI paid.", "Take 2 to 5 days, WL 12, PNR 456, UPI paid."),
    ("It went from 5-6 inches of snow.", "It went from 5 to 6 inches of snow."),
    ("Rs20 is nothing.", "twenty rupees is nothing."),
    ("Prices: ₹50,000, ₹1, ₹2.5 lakh, ₹12.50.", "Prices: fifty thousand rupees, one rupee, two point five lakh rupees, twelve rupees fifty paise."),
    ("Take 2 mg and 5 ml at 8:05 am.", "Take 2 mg and 5 milliliters at 8 oh 5 am."),
    ("We met 10-12 years ago.", "We met 10 to 12 years ago."),
    ("INR 500 only.", "five hundred rupees only."),
    ("Mr. Rs. 20 jokes.", "Mr. twenty rupees jokes."),
    ("Boarding at 18:05 sharp.", "Boarding at 18 oh 5 sharp."),
    ("He walked 100-200 steps.", "He walked 100 to 200 steps."),
    ("Take ₹ 20 to the shop.", "Take twenty rupees to the shop."),
    ("1km, 2km and 3 km.", "1 kilometer, 2 kilometers and 3 kilometers."),
    ("1 kg of gold, 1 km away, 1 ml of water.", "1 kilogram of gold, 1 kilometer away, 1 milliliter of water."),
    ("1.5 km and 0.5 kg.", "1.5 kilometers and 0.5 kilograms."),
    ("It cost Rs. 5. Then more.", "It cost five rupees. Then more."),
    ("₹1,000.", "one thousand rupees."),
    ("₹12.5 crore deal.", "twelve point five crore rupees deal."),
    ("₹0.5 only.", "zero point five rupees only."),
    ("Rs 1.5 lakh.", "one point five lakh rupees."),
    ("She earns ₹2 lakh a month.", "She earns two lakh rupees a month."),
    ("It cost ₹1 lakh.", "It cost one lakh rupees."),
    ("At 9:00 in the morning.", "At 9 o'clock in the morning."),
    ("Do 5-6 steps.", "Do 5 to 6 steps."),
    ("Listen: 1:00 am, 2:00 am, 3:00 am.", "Listen: 1 am, 2 am, 3 am."),
    ("Rs.20", "twenty rupees"),
    ("₹20/-", "twenty rupees"),
    ("Rs 20/-.", "twenty rupees."),
    ("Rs 2,00,000 or Rs 20,000.", "two lakh rupees or twenty thousand rupees."),
    ("price is ₹5,000-₹6,000", "price is five thousand to six thousand rupees"),
    ("a ₹5-10 fee", "a five to ten rupees fee"),
    ("2-3 times.", "2 to 3 times."),
    ("He paid Rs. 1,50,000.", "He paid one lakh fifty thousand rupees."),
    ("Dr. Rs 5", "Dr. five rupees"),
    ("1 kg", "1 kilogram"),
    ("₹5,000-₹6,000", "five thousand to six thousand rupees"),
    ("My number is 9876543210.", "My number is nine eight seven six five four three two one zero."),
    ("Order 12345678901 shipped.", "Order one two three four five six seven eight nine zero one shipped."),
]
REVIEW_EN_SAME = [
    "Meet me at 5:30 PM tomorrow.",
    "It happened on 2024-12-05 at noon.",
    "On 12/05/2024 we launched.",
    "She was born on 3-4-1990.",
    "Update to iOS 18.2 now.",
    "Install v2.0 today.",
    "Version 3.1.4 shipped.",
    "Call 555-1234 right now.",
    "Dial 1-800-555-0199 for help.",
    "My number is 98765-43210.",
    "Open 9 to 5, Monday-Friday.",
    "Pages 10-15 are missing.",
    "We won 3-2 in overtime.",
    "The score was 21-17.",
    "Open 24/7, all year.",
    "5G is here and 4K is next.",
    "I drive cars and read PRs 20 through 30.",
    "A 1-2-1 chat with my boss.",
    "ISBN 978-3-16-148410-0 is the book.",
    "Visit https://example.com/page-2/3 for more.",
    "Go to www.site.com/a-5-10/x now.",
    "It cost $5 and 50 cents.",
    "Send 50,000 rupees by Friday.",
    "Parse the html file.",
    "It's Mom's 60th birthday, and the dog's 3rd.",
    "The year 2016 was wild.",
    "In 1999 we partied.",
    "The 1% rule matters.",
    "He got 100% on the test.",
    "My ETA is 10:14 PM.",
    "Download 5 GB of data.",
    "The 3-day weekend.",
    "A 5-star hotel, 2-bedroom flat.",
    "Route 66-A to I-95.",
    "Terminal 3-B is closed.",
    "Room 4-12 on floor 3.",
    "Chapter 2-3 covers it.",
    "The ratio is 3:1 at best.",
    "He scored 4:30 in the mile.",
    "Her time was 2:05:33 for the marathon.",
    "Version 1:05 of the cut.",
    "Between 1-2 pm, then 3-4 pm.",
    "Temperature -5 to 10 degrees.",
    "Mix 1:1 with water.",
    "He's 6'2\" and 180lbs.",
    "The Q3-Q4 numbers are up.",
    "COVID-19 hit in 2020-21.",
    "Level 10-11 is hard.",
    "Type 1-2-3 to start.",
    "There are 1,000 reasons.",
    "She has 2.5 million followers.",
    "The file is 3.5MB.",
    "Item #12-34 in stock.",
    "It's a 9-5 job.",
    "Gate 12:00 is a joke.",
    "The 5-0 rule applies.",
    "Sign in with pin 0-0-7.",
    "Rs is short for rupees.",
    "The RS-485 cable.",
    "Between 10:05-10:30 we ate.",
    "Set alarm 07:05.",
    "The temperature was 22.05 degrees.",
    "Ratio 1.5-2.5 is ideal.",
    "Page 1-2.",
    "Chapters 1–3.",
    "Exactly 2-3.5 hours.",
    "Call me at 12-30pm.",
    "Dr. Rs-Lee.",
    "It's 5kg-10kg of rice.",
    "a 2km-5km route.",
    "Meet at 3.30 pm.",
    "Tel: +91 98765 43210.",
    "The 80-20 rule.",
    "Flight AI-101 departs 0:05.",
    "He lost 1,2 something.",
    "Boeing 737-800 landed.",
    "ISO 9001-2015 certified.",
    "Doing 60 km/h on the highway.",
    "It runs 5 km/h faster.",
    "Flow of 2 ml/min.",
    "Pay $1,000 now.",
    "Jan 5-7 we ship.",
    "June 2024-25 budget.",
    "From 3:00-4:00 pm.",
    "Genesis 1:05 says.",
    "Ep 3:07 of the show.",
    "Hit 50-50 odds.",
    "In 5 mins at 12:30.",
    "iPhone 15-Pro",
    "Over 10-20-30.",
    "He ran 5-3-2 formation.",
    "Win by 1-0.",
    "4-5pm.",
    "Ages 5-12.",
    "I-95 and US-101.",
    "Grades 9-12.",
    "Call 555-1234",
    "98765-43210",
    "Boeing 737-800",
    "ISO 9001-2015",
    "Item #12-34",
    "60 km/h",
    "2 ml/min",
    "$5",
    "24/7",
    "5G",
    "4K",
    "iOS 18.2",
    "v2.0",
    "kmart",
    "html",
    "PRs 20",
    "1-800-555-0199",
    "I-95",
    "10:14 PM",
    "3-4-1990",
    "https://example.com/a-1/2-5?x=10:05",
    "ISBN 978-3-16-148410-0",
    "10:05-10:30",
    "3:00-4:00 pm",
]

REVIEW_HI_CHANGED = [
    ("1947 में आज़ादी मिली।", "उन्नीस सौ सैंतालीस में आज़ादी मिली।"),
    ("सन 2016 में उसने 999 रुपये दिए।", "सन दो हज़ार सोलह में उसने नौ सौ निन्यानवे रुपये दिए।"),
    ("₹1,000 मिले और ₹1 भी।", "एक हज़ार रुपये मिले और एक रुपया भी।"),
    ("₹0 बचे।", "शून्य रुपये बचे।"),
    ("₹1,00,000 की कीमत।", "एक लाख रुपये की कीमत।"),
    ("₹2.5 लाख चाहिए।", "दो दशमलव पाँच लाख रुपये चाहिए।"),
    ("₹50,000 रुपये दिए।", "पचास हज़ार रुपये दिए।"),
    ("50,000 रुपये दिए।", "पचास हज़ार रुपये दिए।"),
    ("Rs 20 लगे, रु. 5 और रु 1 भी।", "बीस रुपये लगे, पाँच रुपये और एक रुपया भी।"),
    ("20% छूट, 2.5% ब्याज, 100% पक्का।", "बीस प्रतिशत छूट, दो दशमलव पाँच प्रतिशत ब्याज, एक सौ प्रतिशत पक्का।"),
    ("6 बजे उठा, 10:14 पर फोन आया, 10:14 बजे आया, 10:00 बजे, 7:05 बजे, 10:00 को।", "छह बजे उठा, दस बजकर चौदह मिनट पर फोन आया, दस चौदह बजे आया, दस बजे, सात बजकर पाँच मिनट, दस बजे को।"),
    ("2-5 दिन में पहुँचेगा, 10–15 लोग।", "दो से पाँच दिन में पहुँचेगा, दस से पंद्रह लोग।"),
    ("१२३ दिन और ०५ बजे और ₹१,०००।", "एक सौ तेईस दिन और पाँच बजे और एक हज़ार रुपये।"),
    ("मैंने 5G और T20 और iPhone 15 और 3 PM पर WL 12 देखा।", "मैंने 5G और T20 और iPhone पंद्रह और तीन PM पर WL बारह देखा।"),
    ("2.50 और 0.5 और 3.14159।", "दो दशमलव पाँच शून्य और शून्य दशमलव पाँच और तीन दशमलव एक चार एक पाँच नौ।"),
    ("12 करोड़ और 5 लाख और 7 हज़ार।", "बारह करोड़ और पाँच लाख और सात हज़ार।"),
    ("₹5 लाख रुपये।", "पाँच लाख रुपये।"),
    ("₹1 रुपया।", "एक रुपया।"),
    ("1,000 की जगह 1000 और 10,00,000।", "एक हज़ार की जगह एक हज़ार और दस लाख।"),
    ("फोन 9876543210 और 98765432101234 और 007।", "फोन नौ आठ सात छह पाँच चार तीन दो एक शून्य और नौ आठ सात छह पाँच चार तीन दो एक शून्य एक दो तीन चार और शून्य शून्य सात।"),
    ("1:30 बजे।", "एक तीस बजे।"),
    ("नंबर 24/7 चालू।", "नंबर चौबीस/सात चालू।"),
    ("Day 1 से 3 तक, 3/4 हिस्सा।", "Day एक से तीन तक, तीन/चार हिस्सा।"),
    ("₹1,000।", "एक हज़ार रुपये।"),
    ("₹1.50 मिले।", "एक रुपया पचास पैसे मिले।"),
    ("₹ 20 लगे।", "बीस रुपये लगे।"),
    ("1,00,00,000 और 12,34,56,789।", "एक करोड़ और बारह करोड़ चौंतीस लाख छप्पन हज़ार सात सौ नवासी।"),
    ("गुरु 5 दिन तक आए।", "गुरु पाँच दिन तक आए।"),
    ("वह गुरु 2 बार मिला", "वह गुरु दो बार मिला"),
    ("10वीं कक्षा और 21वीं सदी", "दसवीं कक्षा और इक्कीसवीं सदी"),
    ("रुपये 20 मिले", "रुपये बीस मिले"),
    ("Rs. 20 और ₹ 5", "बीस रुपये और पाँच रुपये"),
    ("आधा किलो = 0.5 किलो", "आधा किलो = शून्य दशमलव पाँच किलो"),
    ("3.5 किलो और 2 घंटे 30 मिनट", "तीन दशमलव पाँच किलो और दो घंटे तीस मिनट"),
    ("12:30 बजे", "बारह तीस बजे"),
    ("7:05 बजे", "सात बजकर पाँच मिनट"),
    ("12:00 बजे दोपहर", "बारह बजे दोपहर"),
    ("मुझे 1 रुपया दो", "मुझे एक रुपया दो"),
    ("1,000,000 और 1,00,000", "दस लाख और एक लाख"),
    ("1000000 रुपये", "दस लाख रुपये"),
    ("₹100", "एक सौ रुपये"),
    ("₹1,000 रुपये", "एक हज़ार रुपये"),
    ("₹1 लाख", "एक लाख रुपये"),
    ("₹1 हज़ार", "एक हज़ार रुपये"),
    ("₹5 हजार रुपये दिए", "पाँच हजार रुपये दिए"),
    ("5 लाख रुपए", "पाँच लाख रुपए"),
    ("99.9% सही", "निन्यानवे दशमलव नौ प्रतिशत सही"),
    ("0%", "शून्य प्रतिशत"),
    ("10-20%", "दस से बीस प्रतिशत"),
    ("1-2", "एक से दो"),
    ("3 - 4", "तीन - चार"),
    ("प्रति दिन 5-6 बार", "प्रति दिन पाँच से छह बार"),
    ("(5)", "(पाँच)"),
    ("\"6 बजे\" बोला", "\"छह बजे\" बोला"),
    ("आज 5 तारीख है।", "आज पाँच तारीख है।"),
    ("अंक 7, पेज 12।", "अंक सात, पेज बारह।"),
    ("सितंबर 2026 में", "सितंबर दो हज़ार छब्बीस में"),
    ("2016-17 में", "दो हज़ार सोलह-सत्रह में"),
    ("1.5 लाख", "एक दशमलव पाँच लाख"),
    ("साल 1800 में", "साल अठारह सौ में"),
    ("1 से 10", "एक से दस"),
    ("गुरु 5 दिन", "गुरु पाँच दिन"),
    ("10-20% छूट", "दस से बीस प्रतिशत छूट"),
    ("₹1.50", "एक रुपया पचास पैसे"),
    ("₹20/-", "बीस रुपये"),
    ("5-0 से जीते", "पाँच-शून्य से जीते"),
    ("05 बजे", "पाँच बजे"),
]
REVIEW_HI_SAME = [
    "पहली मंज़िल, 1st और 2nd दिन।",
    "2024-12-05 को।",
    "3,5",
    "1,5000",
    "2024-12-05",
]


@pytest.mark.parametrize("text,want", REVIEW_EN_CHANGED)
def test_review_english_rewrites(text, want):
    assert spoken(text, "en") == want


@pytest.mark.parametrize("text", REVIEW_EN_SAME)
def test_review_english_passes_through(text):
    assert spoken(text, "en") == text


@pytest.mark.parametrize("text,want", REVIEW_HI_CHANGED)
def test_review_hindi_rewrites(text, want):
    assert spoken(text, "hi") == want


@pytest.mark.parametrize("text", REVIEW_HI_SAME)
def test_review_hindi_passes_through(text):
    assert spoken(text, "hi") == text


@pytest.mark.parametrize("lang,text,want", [
    # blockers 1-3, exact
    ("en", "Call 555-1234", "Call 555-1234"), ("en", "98765-43210", "98765-43210"),
    ("en", "Boeing 737-800", "Boeing 737-800"), ("en", "ISO 9001-2015", "ISO 9001-2015"),
    ("en", "Item #12-34", "Item #12-34"), ("en", "Call 555-123 times", "Call 555-123 times"),
    ("en", "60 km/h", "60 km/h"), ("en", "2 ml/min", "2 ml/min"), ("en", "1 kg", "1 kilogram"),
    ("en", "2 kg", "2 kilograms"), ("en", "1.5 km", "1.5 kilometers"),
    ("hi", "गुरु 5 दिन", "गुरु पाँच दिन"), ("hi", "रु 5 दिए", "पाँच रुपये दिए"),
    # should-fix
    ("hi", "10-20% छूट", "दस से बीस प्रतिशत छूट"), ("hi", "2024-12-05 को", "2024-12-05 को"),
    ("hi", "₹1.50", "एक रुपया पचास पैसे"), ("hi", "₹2.05", "दो रुपये पाँच पैसे"),
    ("hi", "फोन 9876543210", "फोन नौ आठ सात छह पाँच चार तीन दो एक शून्य"),
    ("en", "Call 9876543210 now", "Call nine eight seven six five four three two one zero now"),
    # nits
    ("hi", "7:05 बजे", "सात बजकर पाँच मिनट"), ("hi", "₹20/-", "बीस रुपये"),
    ("en", "10:05-10:30", "10:05-10:30"), ("en", "3:00-4:00 pm", "3:00-4:00 pm"),
    ("en", "₹5,000-₹6,000", "five thousand to six thousand rupees"), ("en", "₹20/-", "twenty rupees"),
    ("en", "at 7:05", "at 7 oh 5"), ("en", "Genesis 1:05", "Genesis 1:05"),
])
def test_review_named_cases(lang, text, want):
    assert spoken(text, lang) == want


# ---- T-063: number_words_en (for engines that read digits one by one) -------------------------

@pytest.mark.parametrize("text,want", [
    ("I have 11 apples and 12 pears.", "I have eleven apples and twelve pears."),
    ("It costs 9001 points.", "It costs nine thousand one points."),
    ("1,00,000 views", "one lakh views"),
    ("12,50,000 views", "twelve lakh fifty thousand views"),
    ("100,000 views", "one hundred thousand views"),
    ("1,234,567", "one million two hundred thirty four thousand five hundred sixty seven"),
    ("999999999", "nine hundred ninety nine million nine hundred ninety nine thousand nine hundred ninety nine"),
    ("0 errors", "zero errors"),
    ("2.5 times", "two point five times"),
    ("20% off", "twenty percent off"),
    ("2.5%", "two point five percent"),
    ("At 4:12 AM we left", "At four twelve AM we left"),
    ("Meet at 10:00.", "Meet at ten o'clock."),
    ("10:00 PM", "ten PM"),
    ("at 7:05", "at seven oh five"),
    ("10:14 pm", "ten fourteen PM"),
    ("7 PM sharp", "seven PM sharp"),
    ("In 2016 we began.", "In twenty sixteen we began."),
    ("In 1947 and 1905, 1900, 2001, 2000", "In nineteen forty seven and nineteen oh five, nineteen hundred, "
                                           "two thousand one, two thousand"),
    ("1500 steps", "one thousand five hundred steps"),
    ("the 1990s", "the nineteen nineties"),
    ("1st, 2nd, 3rd and 21st, 12th, 30th, 100th",
     "first, second, third and twenty first, twelfth, thirtieth, one hundredth"),
    ("₹50,000 saved", "fifty thousand rupees saved"),
    ("Rs 20", "twenty rupees"),
    ("$5 and $1", "five dollars and one dollar"),
    ("2 to 5 days", "two to five days"),
    ("2-5 days", "two to five days"),
    ("5 km", "five kilometers"),
    ("60 km/h", "sixty km/h"),
    ("iOS 18.2 is out", "iOS eighteen point two is out"),
    ("Call 9876543210 now", "Call nine eight seven six five four three two one zero now"),
    ("+91 98765 43210", "nine one nine eight seven six five four three two one zero"),
    ("007", "zero zero seven"),
    ("It takes 11.", "It takes eleven."),
    ("3 of every 10 refunds took more than 5 days.", "three of every ten refunds took more than five days."),
])
def test_number_words_en(text, want):
    assert st.number_words_en(text) == want
    assert st.number_words_en(want) == want                 # running it twice changes nothing


NUMBER_WORDS_UNCHANGED = [
    "Nobody knows!", "So why does a refund still take a whole week?", "Your phone is quicker than your bank.",
    "Boeing 737-800", "5G is here", "T20 fever", "an A320 landed", "B2B sales", "on 2024-12-05", "v1.2.3 shipped",
    "24/7 support", "score 3-2", "#1 film", "at 10:14:05 exactly", "12/05/2024", "IP 192.168.1.1", "H2O", "MP3 file",
    "the PS5 launch", "K2 is tall", "call 1-800-555-0199", "ISO 9001-2015", "a 3D film", "an 8K screen", "4x4 grid",
    "user_42 logged in", "mail a1@b.co", "x86 chips", "Covid-19", "R2-D2 beeps", "U2 on tour", "top10 list",
    "1080p video", "5GB plan", "WD-40", "F1 race", "G20 summit", "Web3", "USB-C 3.2-1", "one two three",
    "eleven days", "twenty percent", "",
]


def test_number_words_en_leaves_these_alone():
    assert len(NUMBER_WORDS_UNCHANGED) >= 40
    for text in NUMBER_WORDS_UNCHANGED:
        assert st.number_words_en(text) == text, text


def test_number_words_en_never_raises_and_spoken_is_unchanged(monkeypatch):
    assert spoken("I have 11 apples.", "en") == "I have 11 apples."
    monkeypatch.setattr(st, "spoken_en", lambda t: 1 / 0)
    assert st.number_words_en("11 apples") == "11 apples"
