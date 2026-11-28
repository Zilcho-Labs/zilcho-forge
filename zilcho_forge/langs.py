"""Turn the many ways of writing a language into one ISO 639-2 code."""

# two-letter code -> ISO 639-2 code (the "bibliographic" form, e.g. fre/ger/chi)
_TWO = dict(pair.split(":") for pair in """
aa:aar ab:abk ae:ave af:afr ak:aka am:amh an:arg ar:ara as:asm av:ava ay:aym az:aze
ba:bak be:bel bg:bul bh:bih bi:bis bm:bam bn:ben bo:tib br:bre bs:bos ca:cat ce:che
ch:cha co:cos cr:cre cs:cze cu:chu cv:chv cy:wel da:dan de:ger dv:div dz:dzo ee:ewe
el:gre en:eng eo:epo es:spa et:est eu:baq fa:per ff:ful fi:fin fj:fij fo:fao fr:fre
fy:fry ga:gle gd:gla gl:glg gn:grn gu:guj gv:glv ha:hau he:heb hi:hin ho:hmo hr:hrv
ht:hat hu:hun hy:arm hz:her ia:ina id:ind ie:ile ig:ibo ii:iii ik:ipk io:ido is:ice
it:ita iu:iku ja:jpn jv:jav ka:geo kg:kon ki:kik kj:kua kk:kaz kl:kal km:khm kn:kan
ko:kor kr:kau ks:kas ku:kur kv:kom kw:cor ky:kir la:lat lb:ltz lg:lug li:lim ln:lin
lo:lao lt:lit lu:lub lv:lav mg:mlg mh:mah mi:mao mk:mac ml:mal mn:mon mr:mar ms:may
mt:mlt my:bur na:nau nb:nob nd:nde ne:nep ng:ndo nl:dut nn:nno no:nor nr:nbl nv:nav
ny:nya oc:oci oj:oji om:orm or:ori os:oss pa:pan pi:pli pl:pol ps:pus pt:por qu:que
rm:roh rn:run ro:rum ru:rus rw:kin sa:san sc:srd sd:snd se:sme sg:sag si:sin sk:slo
sl:slv sm:smo sn:sna so:som sq:alb sr:srp ss:ssw st:sot su:sun sv:swe sw:swa ta:tam
te:tel tg:tgk th:tha ti:tir tk:tuk tl:tgl tn:tsn to:ton tr:tur ts:tso tt:tat tw:twi
ty:tah ug:uig uk:ukr ur:urd uz:uzb ve:ven vi:vie vo:vol wa:wln wo:wol xh:xho yi:yid
yo:yor za:zha zh:chi zu:zul
iw:heb in:ind ji:yid
""".split())

# other three-letter spellings of the codes above
_ALTERNATES = dict(pair.split(":") for pair in """
bod:tib ces:cze cym:wel deu:ger ell:gre eus:baq fas:per fra:fre hye:arm isl:ice
kat:geo mkd:mac mri:mao msa:may mya:bur nld:dut ron:rum slk:slo sqi:alb zho:chi
scr:hrv scc:srp pob:por
""".split())

# three-letter codes without a two-letter form that turn up in video files
_OTHERS = frozenset("ast cmn fil gsw haw mai mis mul nds sco yue zxx".split())

_NAMES = dict(pair.split(":") for pair in """
afrikaans:afr albanian:alb arabic:ara armenian:arm basque:baq bengali:ben bulgarian:bul
burmese:bur cantonese:yue castilian:spa catalan:cat chinese:chi croatian:hrv czech:cze
danish:dan dutch:dut english:eng estonian:est farsi:per filipino:fil finnish:fin
flemish:dut french:fre galician:glg georgian:geo german:ger greek:gre hebrew:heb
hindi:hin hungarian:hun icelandic:ice indonesian:ind irish:gle italian:ita japanese:jpn
kannada:kan korean:kor latin:lat latvian:lav lithuanian:lit macedonian:mac malay:may
malayalam:mal mandarin:chi maori:mao marathi:mar norwegian:nor persian:per polish:pol
portuguese:por punjabi:pan romanian:rum russian:rus serbian:srp slovak:slo slovenian:slv
spanish:spa swahili:swa swedish:swe tagalog:tgl tamil:tam telugu:tel thai:tha
tibetan:tib turkish:tur ukrainian:ukr urdu:urd vietnamese:vie welsh:wel
""".split())

_CODES = frozenset(_TWO.values()) | _OTHERS


def norm_lang(code: str | None) -> str:
    """ISO 639-2 code for a language code or English name; "und" when empty or unknown.

    A region or script suffix ("en-US", "zh_Hans") is ignored."""
    if not code:
        return "und"
    text = code.strip().lower().replace("_", "-").split("-")[0]
    if text in _CODES:
        return text
    return _TWO.get(text) or _ALTERNATES.get(text) or _NAMES.get(text) or "und"
