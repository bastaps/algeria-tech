"""Blocage TOTAL (décision de l'éditeur, 2026-12-27) des sujets d'accusation entre États, pays ou groupes de personnes :
cyberattaques / piratage / espionnage / sabotage / ingérence ou sanctions attribués à un pays, une nationalité, un État ou un groupe désigné,
sur la base d'affirmations de médias ou d'agences étrangers (cas du 2026-12-27 : « hackers nord-coréens » d'après TechCrunch / FBI).
Aucun article de ce type n'est publié par les circuits automatiques (revue de presse, circuit cloud et PC, brouillons, express, mails).

accusation(titre, texte="") → (True, raison) ou (False, "")
Usage : python accusations.py "<titre>" "<texte>" → imprime « bloque : raison » ou « ok »."""
import re
import sys
import unicodedata

PAYS = (r"chin\w*|russ\w*|iran\w*|isra[ée]l\w*|palestin\w*|am[ée]ricain\w*|[ée]tats?-unis|usa|nord[- ]cor[ée]\w*|cor[ée]e du nord|cor[ée]e|nord[- ]korea\w*|north korea\w*|"
        r"china|chinese|russia\w*|iran|israel\w*|syri\w*|irak\w*|iraq\w*|turqu\w*|turk\w*|cuba\w*|v[ée]n[ée]zu[ée]l\w*|venezuela\w*|pakistan\w*|indi(?:e|en\w*)|afghan\w*|"
        r"saoudi\w*|saudi\w*|[ée]mirat\w*|qatar\w*|maroc\w*|morocc\w*|tunisi\w*|[ée]gypt\w*|egypt\w*|libye|libyen\w*|libya\w*|soudan\w*|ukrain\w*|belarus\w*|bi[ée]lorus\w*|"
        r"vietnam\w*|myanmar|birman\w*|serbe\w*|kosovo\w*|armeni\w*|azerba[ïi]dj\w*|"
        r"hamas|hezbollah|houthis?|al[- ]qa[ïi]da|daech|isis|taliban\w*")
CYBER = (r"hack\w*|pirat\w*|cyber[- ]?(?:attaque|espionnage|guerre|op[ée]ration|arm[ée]e|criminel|menace)\w*|cyberattack\w*|cyberwar\w*|espion\w*|spy\w*|spyware|logiciels? espions?|"
         r"sabotage\w*|sabot\w*|ransomware|ran[çc]ongiciel\w*|apt ?\d*|lazarus|fancy bear|sandworm|volt typhoon|salt typhoon|ing[ée]rence\w*|d[ée]sinformation|propagande|"
         r"vol de crypto\w*|crypto\w* vol[ée]\w*|fuite de donn[ée]es|data breach|breach|intrusion\w*|infiltr\w*")
ATTRIB = (r"soutenus? par (?:un|l'|le|les)\s*(?:[ée]tat|gouvernement|r[ée]gime)|parrain[ée]\w* par (?:un|l'|le)\s*(?:[ée]tat|gouvernement)|state[- ]sponsored|nation[- ]state|"
          r"li[ée]s? (?:à|au|aux) (?:la|le|l'|les)\s*\w+|attribu\w+ (?:à|au|aux)|accus\w+ (?:de|d'|par|la|le|l'|les)|accusations?|accuse\w*|incrimin\w+|mis en cause|"
          r"selon (?:le )?(?:fbi|cia|nsa|pentagone|d[ée]partement|minist[èe]re de la justice|washington|londres)|d[ée]partement de la justice|doj|department of justice|fbi|cisa|alleg\w+|reportedly|"
          r"sanctions?\b[^.]{0,40}\b(?:contre|visant|impos[ée]es? [àa]|against|on)|sanction\w* (?:am[ée]ricaines?|europ[ée]ennes?|occidentales?)|embargo\w*|blacklist\w*|liste noire")


def _n(s):
    s = unicodedata.normalize("NFKC", str(s or ""))
    return s


def accusation(titre, texte=""):
    t = _n(titre)
    debut = f"{t} {_n(texte)[:900]}"
    cyber_t = re.search(r"\b(?:%s)\b" % CYBER, t, re.I)
    pays_t = re.search(r"\b(?:%s)\b" % PAYS, t, re.I)
    cyber_d = re.search(r"\b(?:%s)\b" % CYBER, debut, re.I)
    pays_d = re.search(r"\b(?:%s)\b" % PAYS, debut, re.I)
    attrib_d = re.search(r"(?:%s)" % ATTRIB, debut, re.I)
    # 1) cyber / espionnage + pays ou nationalité (titre, ou début du texte avec attribution)
    if cyber_t and pays_t:
        return True, f"accusation entre pays : « {cyber_t.group(0)} » + « {pays_t.group(0)} » dans le titre"
    if cyber_d and pays_d and attrib_d:
        return True, f"accusation entre pays : « {cyber_d.group(0)} », « {pays_d.group(0)} », attribution (« {attrib_d.group(0)[:30]} »)"
    # 2) sanctions / accusations visant un pays ou un groupe
    if re.search(r"\b(?:sanctions?|embargo|accus\w+|incrimin\w+|mandat d'arr[êe]t)\b", t, re.I) and pays_t:
        return True, f"accusation ou sanction visant un pays / groupe : « {pays_t.group(0)} »"
    # 3) attribution étatique explicite
    if cyber_d and re.search(r"(?:state[- ]sponsored|nation[- ]state|soutenus? par (?:un|l')\s*[ée]tat|parrain\w+ par (?:un|l')\s*[ée]tat|[ée]tatique)", debut, re.I):
        return True, "attaque ou espionnage attribué à un État"
    return False, ""


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    b, r = accusation(sys.argv[1] if len(sys.argv) > 1 else "", sys.argv[2] if len(sys.argv) > 2 else "")
    print(f"bloque : {r}" if b else "ok")
