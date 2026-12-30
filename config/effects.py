"""Numbers and word lists for the retention edit: what may appear, how often, how loud."""

# start_gap: least time between two visual changes. fill: longest stretch with none.
EFFECT_LEVELS = {
    "off": None,
    "light": {"start_gap": 4.0, "fill": 9.0, "caps": {"board": 1, "stat": 1, "broll": 1}},
    "full": {"start_gap": 2.5, "fill": 5.0, "caps": {"board": 1, "stat": 2, "broll": 2}},
}
HOOK_SECONDS = 3.5          # the opening belongs to the title and the zoom-out
HOOK_ZOOM = (1.15, 2.5)     # starts here, settles to 1.0 after this many seconds
PUNCH_ZOOM = 1.22
J_CUT = 0.2                 # a new sentence is heard this long before the picture changes
SECONDS = {"stat": 2.2, "broll": 2.6}

# Loudness of each sound, measured over its loudest 50 ms.
SFX_DB = {"whoosh": -20.0, "pop": -18.0, "bass": -16.0, "chalk": -27.0}
BOARD_SECONDS = 12.0         # longest time away from the speaker
MUSIC_TALK_DB = -28.0
MUSIC_PAUSE_DB = -18.0

MOODS = {
    "funny": "fun", "hype": "hype", "emotional": "emotional",
    "educational": "focus", "story": "story",
}

NUMBER_WORDS = set(
    "two three four five six seven eight nine ten twenty thirty forty fifty sixty seventy "
    "eighty ninety hundred das bees pachas sau hazaar".split()
)
NUMBER_UNITS = set(
    "percent % crore crores lakh lakhs million billion trillion thousand hundred years months "
    "weeks days hours minutes times x rupees dollars saal mahine din ghante करोड़ लाख हज़ार हजार "
    "प्रतिशत साल महीने दिन".split()
)
LARGE_UNITS = set("crore lakh million billion trillion percent करोड़ लाख".split())
# Words that carry the feeling of a line: shown larger and in their own colour.
STRONG_WORDS = set(
    "secret secrets mistake mistakes galti galtiyan galat wrong truth sach jhooth lie never kabhi "
    "biggest worst best free shocking crazy insane danger dangerous khatarnak fear darr dar regret "
    "failure fail failed lost quit fired death maut love pyaar pyar hate nafrat dream dreams sapna "
    "sapne zindagi success risk warning power freedom broke crore crorepati million billion "
    "impossible guarantee destroy barbaad tabah".split()
)
# Said twice by accident. "dheere dheere" and "very very" are said twice on purpose.
STUTTER_WORDS = set(
    "i the a an to and we you he she it is was my in of so that this main mein toh to ki ka ke ko "
    "ye yeh wo woh hum aur matlab agar jo".split()
)
