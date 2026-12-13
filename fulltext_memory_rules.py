"""Multilingual lexical signals for a paired title/body historical-memory test."""

import re
import unicodedata


RULES = {
    "archive-research": (
        r"\b(?:archiv\w*|arxiv\w*|архив\w*|արխիվ\w*|arhiv\w*|мұрағат\w*|desen\w*|"
        r"manuscript\w*|рукопис\w*|əlyazma\w*|ձեռագր\w*|қолжазба\w*|primary sources|первичн\w* источни\w*)",
        r"\b(?:heritage|monuments?|historical\w*|наследи\w*|памятник\w*|историческ\w*|рукопис\w*|miras\w*|"
        r"ժառանգություն\w*|patrimoni\w*|monument\w*|мұра\w*|эстелик\w*|ýadygärlik\w*|мерос\w*)",
        r"\b(?:study|research\w*|catalogu\w*|preserv\w*|digitiz\w*|research group|working group|"
        r"изучен\w*|исслед\w*|сохранен\w*|каталогизац\w*|оцифров\w*|çalışma\w*|tədqiq\w*|"
        r"ուսումնասիր\w*|cercet\w*|conserv\w*|зертте\w*|öwren\w*)",
    ),
    "commemorative-practice": (
        r"\b(?:д(?:ень|ня|ню|нем|нё?м|не) памяти|памяти жертв|почт[ияи]\w* память|в память о|минут\w* молчания|"
        r"(?:day of remembrance|remembrance day|in memory of|minute of silence|commemorat\w*|memorial ceremony)|"
        r"anım günü|xatirəsinə|şəhidlərin xatirə\w*|հիշատակի\w*|ցեղասպանության զոհերի\w*|"
        r"ziua comemor\w*|în memoria|minut\w* de reculegere|қаза тапқандарды еске алу|hatırasına|hatyrasyna)",
        r"\b(?:акци\w*|церемон\w*|возлож\w*|минут\w*|жертв\w*|погибш\w*|ветеран\w*|памятник\w*|"
        r"ceremon\w*|victims?|fallen|wreath\w*|minute of silence|memorial\w*|şəhid\w*|mərasim\w*|"
        r"արարողություն\w*|զոհ\w*|victim\w*|coroan\w*|război\w*|рәсім\w*|гүл шоқ\w*|hatyra\w*)",
    ),
    "independence-retrospective": (
        r"\b(?:independen\w*|sovereign\w*|независим\w*|суверен\w*|müstəqill\w*|անկախությ\w*|"
        r"тәуелсіз\w*|garaşsyz\w*|mustaqil\w*|истиқлол\w*)",
        r"\b(?:retrospectiv\w*|then[-– ]and[-– ]now|dawn of independence|since (?:the )?independence|first years of independence|"
        r"years? of sovereignty|since 199[0-5]|начал\w* независимост\w*|первые годы независим\w*|"
        r"путь к независим\w*|от советск\w*|ретроспектив\w*|истори\w* государственност\w*|"
        r"independenț\w* din 199[0-5]|independenț\w*\s+(?:în|din) 199[0-5]|անկախության պատմ\w*|"
        r"тәуелсіздіктің алғашқы жылдар\w*|garaşsyzlygyň ilkinji ýyl\w*)",
    ),
    "historical-exhibition": (
        r"\b(?:museum|exhibition|музе[йеяю]\w*|выстав\w*|экспози\w*|sərgi\w*|muzey\w*|"
        r"թանգարան\w*|ցուցահանդես\w*|muzeu\w*|expoziți\w*|көрме\w*|музей\w*|sergi\w*)",
        r"\b(?:historical heritage|archival photograph\w*|archival material\w*|"
        r"историческ\w* наследи\w*|архивн\w* (?:фото\w*|материал\w*|документ\w*)|"
        r"памятник\w* архитектур\w*|истори\w* ремесл\w*|отража\w* истори\w*|"
        r"patrimoni\w* (?:istoric\w*|arhitectural\w*)|memoria istoric\w*|tarixi irs\w*|тарихи мұра\w*)",
    ),
}

COMPILED = {name: tuple(re.compile(value) for value in signals) for name, signals in RULES.items()}


def signals(title, paragraphs=()):
    """Return rules found in the title or within two neighboring body paragraphs."""
    presentation = [str(title)]
    presentation.extend(f"{paragraph} {paragraphs[i + 1] if i + 1 < len(paragraphs) else ''}"
                        for i, paragraph in enumerate(paragraphs))
    matches = {}
    for i, chunk in enumerate(presentation):
        body = unicodedata.normalize("NFKC", chunk).casefold().replace("ё", "е")
        for name, patterns in COMPILED.items():
            if name not in matches and all(pattern.search(body) for pattern in patterns):
                matches[name] = "title" if i == 0 else "body"
    return matches
