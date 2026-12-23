"""What Genie may say: dish names it can vouch for, and the language of its replies."""
import re

# ---------- dish names ----------

CUISINES = ["South Indian", "North Indian", "Chinese", "Street Food", "Healthy", "Seafood", "Biryani",
            "Desserts"]
# Words in dish names that do not name a dish by themselves ("something with paneer").
_INGREDIENTS = set("""veg chicken paneer egg mutton fish prawn crab peanut fruit lemon chocolate butter
                      special regular large combo coastal grilled fried masala dry""".split())
# Common dishes Twiggy does not sell, so a made-up suggestion is noticed.
_ELSEWHERE = set("""lassi samosa pizza burger naan roti momo kebab korma pulao kheer halwa jalebi pasta
                    sandwich soup shawarma kulfi raita tandoori sushi idiyappam poha paratha""".split())


def _words(text):
    return [w[:-1] if len(w) > 3 and w.endswith("s") else w for w in re.findall(r"[a-z]+", text.lower())]


class DishNames:
    """Finds dish names in a reply that no tool result (and no user message) contained."""

    def __init__(self, catalogue):
        self.vocabulary = {w for name in catalogue for w in _words(name)} | _ELSEWHERE

    def unverified(self, reply, known, user_texts):
        """`known` are dish and restaurant names from tool results in this conversation."""
        sources = [set(_words(n)) for n in [*known, *CUISINES]] + [set(_words(t)) for t in user_texts]
        found = []
        for piece in re.split(r"[^\w\s'-]|\n", reply):
            run = []
            for word in [*_words(piece), ""]:
                if word in self.vocabulary:
                    run.append(word)
                    continue
                if set(run) - _INGREDIENTS and not any(set(run) <= s for s in sources):
                    found.append(" ".join(run))
                run = []
        return found


# ---------- language ----------

_SCRIPTS = [("Hindi", "\u0900", "\u097f"), ("Bengali", "\u0980", "\u09ff"), ("Punjabi", "\u0a00", "\u0a7f"),
            ("Gujarati", "\u0a80", "\u0aff"), ("Tamil", "\u0b80", "\u0bff"), ("Telugu", "\u0c00", "\u0c7f"),
            ("Kannada", "\u0c80", "\u0cff"), ("Malayalam", "\u0d00", "\u0d7f")]
_HINGLISH = set("""aap aapka aapke aapko abhi acha accha achha aur bas batao bataiye bhai bhej bhi bina bolo
    chahiye chaiye dedo dijiye haan haanji hai hain hoga hoon hua jaldi kam karo kar kardo karna kaise kitna kitne kuch kya
    khana khane lao lekin liye mangwa mangao manga mat mein mera mujhe nahi nahin rehne sasta sakta sakte
    teekha tikha theek thik thoda wala wali yaar zyada ji ek""".split())


def language(text, before=()):
    """English, Hinglish, or the language of an Indian script. Emoji and numbers keep the previous one."""
    for name, low, high in _SCRIPTS:
        if any(low <= c <= high for c in text):
            return name
    words = re.findall(r"[a-z]+", text.lower())
    if before and set(words) <= {"yes", "ok", "okay"}:  # what the Confirm button sends; says no language
        return language(before[-1], before[:-1])
    if words:
        return "Hinglish" if _HINGLISH & set(words) else "English"
    return language(before[-1], before[:-1]) if before else "English"


REPLY_IN = {"English": "the language of the message, normally English, in Latin script",
            "Hinglish": "Hinglish: Hindi in Latin letters"}


def reply_in(name):
    return REPLY_IN.get(name, f"{name}, in {name} script, but dish and restaurant names exactly as given")


_TEXT = {
    "English": {
        "preview": "Here is your order from {restaurant}:\n{lines}\nTotal ₹{total}, arriving in about {eta} minutes.",
        "note": "Please note: {concerns}. I will check with you once more before ordering.",
        "ask": "Say yes to order, or tell me what to change.",
        "placed": "Order placed with {restaurant}:\n{lines}\nTotal ₹{total}, arriving in about {eta} minutes. "
                  "You can cancel in the first two minutes.",
        "status": "Your order from {restaurant} is {status}.",
        "again": "One more check: {concerns}. Do you still want to order? Say yes to place it.",
        "already": "That order was already placed.",
        "stale": "Your cart changed or the preview expired, so I have not ordered yet.",
        "no_order": "I could not place the order. {why}",
        "no_preview": "I can't preview this order. {why}",
        "steps": "That took more steps than I allow for one message. Could you tell me a little more exactly "
                 "what you want?",
        "lost": "Sorry, I did not get that. What would you like to eat?",
        "nothing": "I could not find that.",
        "instead": "I did find {dishes}. Would you like one of these instead?",
        "over_2000": "the total of ₹{total} is above ₹2,000",
        "over_profile_budget": "₹{total} is above your usual budget",
        "unverified_allergen": "Twiggy cannot check these dishes for {unverified}",
    },
    "Hinglish": {
        "preview": "{restaurant} se aapka order:\n{lines}\nTotal ₹{total}, lagbhag {eta} minute mein pahunchega.",
        "note": "Dhyan dein: {concerns}. Order karne se pehle main ek baar aur poochunga.",
        "ask": "Order karne ke liye haan bolein, ya batayein kya badalna hai.",
        "placed": "{restaurant} se order ho gaya:\n{lines}\nTotal ₹{total}, lagbhag {eta} minute mein pahunchega. "
                  "Pehle do minute mein cancel kar sakte hain.",
        "status": "{restaurant} se aapka order: {status}.",
        "again": "Ek baar aur confirm karein: {concerns}. Kya phir bhi order karna hai? Haan bolein to kar dunga.",
        "already": "Yeh order pehle hi ho chuka hai.",
        "stale": "Cart badal gaya ya preview expire ho gaya, isliye abhi order nahi kiya.",
        "no_order": "Order nahi ho paya. {why}",
        "no_preview": "Preview nahi bana paya. {why}",
        "steps": "Isme bahut zyada steps lag gaye. Thoda aur saaf batayein ki kya chahiye?",
        "lost": "Maaf kijiye, samajh nahi aaya. Aap kya khana chahenge?",
        "nothing": "Yeh nahi mila.",
        "instead": "Yeh mila: {dishes}. Inmein se kuch chahiye?",
        "over_2000": "total ₹{total} hai, jo ₹2,000 se zyada hai",
        "over_profile_budget": "₹{total} aapke usual budget se zyada hai",
        "unverified_allergen": "Twiggy in dishes mein {unverified} check nahi kar sakta",
    },
    "Hindi": {
        "preview": "{restaurant} से आपका ऑर्डर:\n{lines}\nकुल ₹{total}, लगभग {eta} मिनट में पहुँचेगा।",
        "note": "ध्यान दें: {concerns}। ऑर्डर करने से पहले मैं एक बार और पूछूँगा।",
        "ask": "ऑर्डर करने के लिए हाँ कहें, या बताएँ क्या बदलना है।",
        "placed": "{restaurant} से ऑर्डर हो गया:\n{lines}\nकुल ₹{total}, लगभग {eta} मिनट में पहुँचेगा। "
                  "पहले दो मिनट में रद्द कर सकते हैं।",
        "status": "{restaurant} से आपका ऑर्डर: {status}।",
        "again": "एक बार और पुष्टि करें: {concerns}। क्या फिर भी ऑर्डर करना है? हाँ कहें तो कर दूँगा।",
        "already": "यह ऑर्डर पहले ही हो चुका है।",
        "stale": "कार्ट बदल गया या प्रीव्यू की समय सीमा खत्म हो गई, इसलिए अभी ऑर्डर नहीं किया।",
        "no_order": "ऑर्डर नहीं हो पाया। {why}",
        "no_preview": "प्रीव्यू नहीं बना पाया। {why}",
        "steps": "इसमें बहुत ज़्यादा चरण लग गए। थोड़ा और साफ़ बताएँ कि क्या चाहिए?",
        "lost": "माफ़ कीजिए, समझ नहीं आया। आप क्या खाना चाहेंगे?",
        "nothing": "यह नहीं मिला।",
        "instead": "यह मिला: {dishes}। इनमें से कुछ चाहिए?",
        "over_2000": "कुल ₹{total} है, जो ₹2,000 से ज़्यादा है",
        "over_profile_budget": "₹{total} आपके सामान्य बजट से ज़्यादा है",
        "unverified_allergen": "Twiggy इन डिशों में {unverified} की जाँच नहीं कर सकता",
    },
}


def write(name, key, **values):
    """Text from code. Languages without a translation get English."""
    return _TEXT.get(name, _TEXT["English"])[key].format(**values)
