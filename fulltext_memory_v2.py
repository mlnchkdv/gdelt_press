"""Additional multilingual signals for thematic screening of news articles."""

import re
import unicodedata


RULES = {
    "memorial-visit": (
        r"\b(?:memorial\w*|monument\w*|cenotaph\w*|eternal flame|мемориал\w*|памятник\w*|вечн\w* огн\w*|"
        r"памятн\w* акци\w*|omagiu\w*|memoriei|comemor\w*|homenaj\w*|"
        r"xatirə\w*|abidə\w*|şəhidlər xiyabanı|հուշահամալիր\w*|հուշարձան\w*|еске алу|мәңгілік алау)",
        r"\b(?:laid (?:a |the )?wreaths?|placed (?:a |the )?wreaths?|laying (?:of )?(?:wreaths?|flowers)|"
        r"paid (?:tribute|respects)|memorial (?:rall(?:y|ies)|service)|dedicated to the memory|"
        r"возлож\w* (?:\w+ ){0,3}(?:цвет\w*|вен\w*)|поминальн\w* служб\w*|"
        r"depun\w* de flori|au depus flori|flori drept omagiu|"
        r"(?:a |au )?comemorat victim\w*|gül\w* qoy\w*|əklil\w* qoy\w*|"
        r"ծաղիկներ են խոնարհել|հարգանքի տուրք|гүл шоқ\w* қой\w*)",
    ),
    "intangible-designation": (
        r"\b(?:intangible cultural heritage|intangible heritage|living heritage|нематериальн\w* (?:культурн\w* )?наследи\w*|"
        r"patrimoni\w* (?:cultural )?imaterial\w*|qeyri.maddi mədəni irs|ոչ նյութական մշակութային ժառանգություն|"
        r"материалдық емес мәдени мұра|nomoddiy madaniy meros)",
        r"\b(?:unesco|юнеско|յունեսկօ|յունեսկո|unesko)\b",
        r"\b(?:representative list|inscrib\w*|inclusion|safeguard\w*|transmit\w*|tradition\w*|"
        r"спис\w*|включ\w*|передач\w*|охран\w*|сохран\w*|традиц\w*|"
        r"list\w*|înscri\w*|tradiți\w*|salvgard\w*|siyahı\w*|qorun\w*|"
        r"ավանդույթ\w*|ցանկ\w*|тізім\w*|қорға\w*|ro.yxat\w*)",
    ),
    "commemorative-object": (
        r"\b(?:commemorative (?:coins?|stamps?|medals?)|юбилейн\w* (?:монет\w*|марк\w*|медал\w*)|"
        r"памятн\w* (?:монет\w*|почтов\w* марк\w*|медал\w*)|moned\w* comemorativ\w*|"
        r"timb\w* comemorativ\w*|xatirə sikkə\w*|հուշադրամ\w*|ескерткіш монета\w*)",
        r"\b(?:dedicat\w*|issued|issue of|mint\w*|unveil\w*|anniversary|centenar\w*|"
        r"выпу\w*|посвящ\w*|поступ\w* в обращени\w*|\d{2,3}[-– ]лети\w*|"
        r"emis|lans\w*|anivers\w*|\d{2,3} de ani|burax\w*|թողարկ\w*|шығар\w*)",
    ),
    "war-museum": (
        r"\b(?:victory museum|war museum|military history museum|war memorial complex|"
        r"музе\w* победы|военно.историческ\w* музе\w*|музе\w* войн\w*|"
        r"muzeu\w* (?:al )?(?:victoriei|războiului)|zəfər muzey\w*|հաղթանակի թանգարան\w*|жеңіс музей\w*)",
        r"\b(?:open\w*|inaugur\w*|exhibi\w*|dedicat\w*|memorial\w*|"
        r"откры\w*|экспози\w*|посвящ\w*|мемориал\w*|dedic\w*|expozi\w*|açıl\w*|բաց\w*|ашыл\w*)",
    ),
    "historical-violence-testimony": (
        r"\b(?:historical justice|historical deportat\w*|mass deportat\w*|genocide\w*|atrocit\w*|"
        r"историческ\w* справедливост\w*|массов\w* (?:депортаци\w*|репресси\w*)|депортаци\w*|геноцид\w*|"
        r"genocid\w*|deportări\w*|soyqırım\w*|ցեղասպան\w*|ոճրագործ\w*|қуғын.сүргін\w*)",
        r"\b(?:testimon\w*|oral histor\w*|survivor\w* voices|digital exhibition|"
        r"свидетельств\w* (?:жертв|выживш\w*)|устн\w* истори\w*|архив\w* свидетельств\w*|"
        r"цифров\w* выстав\w*|конференц\w* .{0,80}историческ\w* справедливост\w*|"
        r"mărturi\w*|supraviețuitor\w*|şahidlik\w*|վկայությ\w*|վերապրա\w*|"
        r"մոռաց\w*|ցուցադր\w*|հիշողությ\w*|куәгер\w*)",
    ),
    "history-book-launch": (
        r"\b(?:book launch|book presentation|new (?:book|volume)|published (?:a |the )?(?:book|volume)|"
        r"презентаци\w* (?:историческ\w* )?(?:книг\w*|сборник\w*)|издани\w* (?:книг\w*|сборник\w*)|"
        r"lansar\w* (?:cărți\w*|cărţ\w*|volum\w*)|volumul.{0,220}lansat|"
        r"kitab\w* təqdimat\w*|գրքի շնորհանդես\w*|кітап\w* таныстыр\w*)",
        r"\b(?:historian\w*|historical sources|travel accounts|archival\w*|memoirs?|"
        r"историк\w*|архив\w*|мемуар\w*|историческ\w* источни\w*|"
        r"istori[ce]\w*|mărturi\w*|relatăr\w*|secol\w*|tarixçi\w*|պատմաբան\w*|тарихшы\w*)",
    ),
    "art-retrospective": (
        r"\b(?:retrospective (?:show|exhibition)|exhibition of works|solo exhibition|"
        r"ретроспектив\w* выстав\w*|персональн\w* выстав\w*|выстав\w* (?:работ|произведений)|"
        r"expoziți\w* (?:retrospectiv\w*|personal\w*)|fərdi sərgi\w*|անհատական ցուցահանդես\w*|жеке көрме\w*)",
        r"\b(?:anniversar\w*|\d{2,3}(?:th|st|nd|rd) birthday|in memory|retrospective|"
        r"юбиле\w*|\d{2,3}[-– ]лети\w*|памяти|ретроспектив\w*|"
        r"anivers\w*|retrospectiv\w*|illiy\w*|հոբելյա\w*|мерейтой\w*)",
    ),
}

COMPILED = {name: tuple(re.compile(value) for value in patterns) for name, patterns in RULES.items()}


def additional_signals(title, paragraphs=()):
    """Match a meaningful combination within the headline or two adjacent paragraphs."""
    windows = (("title", str(title)), *(
        ("body", " ".join(paragraphs[i:i + 2])) for i in range(len(paragraphs))
    ))
    matches = {}
    for location, window in windows:
        normalized = unicodedata.normalize("NFKC", window).casefold().replace("ё", "е")
        for rule, patterns in COMPILED.items():
            if rule not in matches and all(pattern.search(normalized) for pattern in patterns):
                matches[rule] = location
    return matches
