"""How the important words look, by what the clip is about.

Ordinary words are always the same plain white font. One word or number in a
phrase gets a large display font and a colour, so the eye knows where to go.
The topic picks the font, the meaning of the word can override the colour.
"""

# family, file, line height and ascent in em (how libass sizes a font), cap height in em
FONTS = {
    "plain": ("Poppins SemiBold", "Poppins-SemiBold.ttf", 1.762, 1.135, 0.70),
    "safe": ("Poppins ExtraBold", "Poppins-ExtraBold.ttf", 1.762, 1.135, 0.71),
    "tall": ("Anton", "Anton-Regular.ttf", 1.7334, 1.4043, 0.86),
    "solid": ("Archivo Black", "ArchivoBlack-Regular.ttf", 1.347, 1.035, 0.69),
    "comic": ("Bangers", "Bangers-Regular.ttf", 1.757, 1.401, 0.72),
    "serif": ("DM Serif Display", "DMSerifDisplay-Regular.ttf", 1.371, 1.036, 0.66),
    "soft": ("Instrument Serif", "InstrumentSerif-Italic.ttf", 1.30, 0.99, 0.72),
}
ITALIC = {"soft"}

LOOKS = {
    "money": {"font": "tall", "color": "#FFC53D", "upper": True},
    "power": {"font": "tall", "color": "#FF8A1F", "upper": True},
    "smart": {"font": "solid", "color": "#5CC8FF", "upper": True},
    "emotional": {"font": "soft", "color": "#FFB3C7", "upper": False},
    "fun": {"font": "comic", "color": "#FF7BDD", "upper": True},
    "story": {"font": "serif", "color": "#FFB86B", "upper": False},
}
# These mean the same thing in every clip, so they keep one colour everywhere.
MEANING = {"number": "#34E07A", "bad": "#FF5C5C", "love": "#FF8FB1"}

BAD_WORDS = set(
    "mistake mistakes galti galtiyan galat wrong jhooth jhoot lie lies worst fail failed failure loss losses "
    "lost nuksan nuksaan danger dangerous khatarnak khatra fear darr dar hate nafrat death maut fired quit broke "
    "warning problem problems scam fraud dhokha toxic stress depression impossible barbaad tabah never kabhi "
    "destroy destroyed crash regret".split()
)
LOVE_WORDS = set("love pyaar pyar mohabbat dil heart maa mom mother papa family parivaar dost friend khushi happiness".split())

# Said often in a clip, these tell what it is about when the AI did not.
TOPIC_WORDS = {
    "money": "paisa paise money crore crores lakh lakhs rupees rupaye salary profit revenue business investment "
             "invest stock stocks market bank loan income funding valuation price tax",
    "power": "success mehnat hardwork discipline goal goals dream sapna sapne motivation habit habits jeet winner "
             "struggle power confidence courage himmat consistency grind upsc exam rank",
    "smart": "ai technology data science research brain dimaag engineer coding software computer psychology learn "
             "study padhai concept system strategy algorithm",
    "emotional": "maa papa mother father family dil pyaar love akela alone ro roya crying dard pain death maut "
                 "breakup shaadi relationship zindagi",
    "fun": "joke funny comedy hasi mazaak prank meme pagal",
}
TOPIC_WORDS = {topic: set(words.split()) for topic, words in TOPIC_WORDS.items()}
GOAL_TOPIC = {"funny": "fun", "emotional": "emotional", "educational": "smart", "hype": "power", "story": "story"}
