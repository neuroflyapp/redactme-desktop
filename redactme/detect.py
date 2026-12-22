"""Vorschläge für sensible Angaben.

Die Erkennung arbeitet in Schichten: präzise Muster mit Prüfregeln, juristische Kontextregeln, lokale
Sprachmodelle und bestätigte Fallzuordnungen. Danach werden alle Treffer auf ganze Wörter und genau auf
die eigentliche Angabe zugeschnitten (ohne Anrede, Artikel oder Satzzeichen) und Überschneidungen aufgelöst.
"""
from collections import Counter, defaultdict
from dataclasses import replace
from statistics import median
import re
import unicodedata

from .model import Hit, RESOURCES, WorkError, normalize, word_pattern
from .names import is_first_name

# Erkennungsumfang: «personal» schlägt Personendaten und schützenswerte Angaben vor. «extended» ergänzt
# Institutionen (Gerichte, Behörden, Kantone) und Ortsnamen ohne Personenbezug.
PERSONAL = "personal"
EXTENDED = "extended"
INSTITUTIONAL = {"GERICHT", "BEHOERDE", "KANTON"}


# ---------------------------------------------------------------------------
# Bausteine
# ---------------------------------------------------------------------------

UPPER = "".join(sorted({chr(code) for code in range(0x41, 0x250) if chr(code).isupper()}))
UP = "[" + re.escape(UPPER) + "]"
LETTER = r"[^\W\d_]"
NAME = rf"{UP}(?:{LETTER}+|(?=['’]{UP}))(?:[-’']{UP}?{LETTER}+)*"
PARTICLES = ("von", "van", "de", "der", "den", "di", "da", "du", "zu", "zur", "vom", "ten", "ter",
             "le", "la", "del", "della", "dos", "das", "y", "bin", "ibn", "al", "el", "af", "av")
PARTICLE = "(?:" + "|".join(PARTICLES) + ")"
PLACE_PREFIX = r"(?:St\.|Sankt|Bad|Le|La|Les|Saint|Sainte|Ste\.|San|Santa|Val|Mont|Port|Bois|Haut|Ober|Unter|Nieder|Alt|Neu)"
PLACE = (
    rf"(?:{PLACE_PREFIX}[ \t]+)?{NAME}"
    rf"(?:[ \t]+(?:am|an|im|bei|ob|sur|sous)[ \t]+{NAME}|[ \t]*\((?:{UP}{{2}}|{NAME})\))?"
)
MONTHS = (
    "Januar|Jänner|Februar|März|Maerz|April|Mai|Juni|Juli|August|September|Oktober|November|Dezember|"
    "January|February|March|May|June|July|October|December|"
    "Jan\\.?|Feb\\.?|Mär\\.?|Mrz\\.?|Apr\\.?|Jun\\.?|Jul\\.?|Aug\\.?|Sept?\\.?|Okt\\.?|Oct\\.?|Nov\\.?|Dez\\.?|Dec\\.?"
)
DATE = (
    rf"(?:\d{{1,2}}[./-]\d{{1,2}}[./-](?:\d{{4}}|\d{{2}})|\d{{4}}-\d{{2}}-\d{{2}}|"
    rf"\d{{1,2}}\.?[ \t]+(?:{MONTHS})[ \t]+\d{{4}}|(?:{MONTHS})[ \t]+\d{{1,2}},?[ \t]+\d{{4}})"
)
# Ein Wert hinter einem Stichwort: Tokens mit mindestens einer Ziffer, getrennt durch einzelne Leerzeichen.
CODE_TOKEN = r"(?=[A-Za-z0-9./_–-]*\d)[A-Za-z0-9][A-Za-z0-9./_–-]*"
CODE_VALUE = rf"(?P<value>{CODE_TOKEN}(?:[ ](?:{CODE_TOKEN}|[A-Z]{{1,3}}(?=[ ]\d))){{0,4}})"
KEY_SEP = r"[ \t]*(?:(?:[:#]|Nr\.?|No\.?)[ \t]*(?:\r?\n[ \t]*)?)?"

IBAN_LENGTHS = {
    "CH": 17, "LI": 17, "DE": 18, "AT": 16, "FR": 23, "IT": 23, "GB": 18, "NL": 14, "BE": 12, "ES": 20,
    "LU": 16, "PT": 21, "PL": 24, "DK": 14, "SE": 20, "NO": 11, "FI": 14, "IE": 18, "CZ": 20, "HU": 24,
    "MC": 23, "SM": 23, "HR": 17, "SI": 15, "SK": 20, "GR": 23, "TR": 22, "RO": 20, "BG": 18,
}
IBAN = (
    r"(?<![A-Za-z0-9])(?:"
    + "|".join(rf"(?i:{country}\d{{2}}(?:[ \t]{{0,2}}[0-9A-Z]){{{length}}})"
               for country, length in IBAN_LENGTHS.items())
    + r")(?![0-9A-Za-z])"
    r"|(?<![A-Za-z0-9])(?P<generic>[A-Z]{2}\d{2}(?:[ \t]?[0-9A-Z]){11,30})(?![0-9A-Za-z])"
)

PATTERNS = {
    "EMAIL": r"(?<![\w.+-])[\w.+-]+@(?:[\w-]+\.)+[A-Za-z]{2,63}(?![\w-])",
    "URL": r"(?<![\w@])(?i:https?://|www\.)[^\s<>()\[\]\"']+[^\s<>()\[\].,;:!?\"'’”]",
    "IBAN": IBAN,
    "AHV": r"(?<![\d.])756(?:[ . ]?\d){10}(?![\d])",
    "TEL": (
        r"(?<![\w+/.])(?:(?:\+|00)[1-9]\d{0,2}[ \t.()/-]*(?:\(0\)[ \t.]*)?|0(?!0)\d{1,4}[ \t.()/–-]+|\(\d{2,5}\)[ \t]*)"
        r"\d(?:[ \t.()/–-]?\d){5,12}(?![\d])"
        r"|(?<![\w.])0\d{9,10}(?![\w.])"
        r"|(?<![\w.])\d{3}[-.]\d{3}[-.]\d{4}(?![\w.])"
        r"|(?i:Tel(?:efon)?\.?|Phone|Mobile|Natel|Handy|Fax)[ \t]*[:.]?[ \t]*(?P<value>\+?\d(?:[ \t./-]?\d){6,14})(?!\d)"
    ),
    "AKTE": (
        r"(?<![\w/])[1-9][A-Z]_\d{1,5}/(?:19|20)\d{2}(?![\w/])"
        r"|(?<![\w-])[A-Z]{2,4}[ .-]?\d{6,9}(?:-[A-Z0-9]{1,4}(?:/[A-Z0-9]{1,4})?)?(?![\w/])"
        r"|(?<![\w/])\d{1,4}[ \t]+[A-Z]{1,5}[ \t]+\d{1,6}/\d{2,4}(?![\w/])"
        r"|(?<![\w-])(?i:Aktenzeichen|Geschäftsnummer|Geschäfts-?Nr\.?|Gesch\.-?Nr\.?|Dossier(?:nummer|-?Nr\.?)|"
        r"Verfahrens(?:nummer|-?Nr\.?)|Prozessnummer|Prozess-?Nr\.?|Az\.|Unser Zeichen|Ihr Zeichen|"
        r"Case[ \t]*(?:No\.?|Number)|Claim[ \t]*(?:No\.?|Number)|File[ \t]*(?:No\.?|Number)|"
        r"Docket[ \t]*(?:No\.?|Number)|Reference)" + KEY_SEP + CODE_VALUE
    ),
    "ID": (
        r"(?<![\d-])\d{3}-\d{2}-\d{4}(?![\d-])"
        r"|(?<![\w-])(?i:Pass(?:nummer|-?Nr\.?)|Reisepass(?:nummer)?|Ausweis(?:nummer|-?Nr\.?)|"
        r"Identitätskarte(?:nummer)?|ID-Karte|Versicherten(?:nummer|-?Nr\.?)|Sozialversicherungsnummer|"
        r"SV-?Nr\.?|Steuer(?:-?ID|identifikationsnummer|nummer|-?Nr\.?)|Personal(?:nummer|-?Nr\.?)|"
        r"Kunden(?:nummer|-?Nr\.?)|Patienten(?:nummer|-?Nr\.?)|Fallnummer|Schaden(?:nummer|-?Nr\.?)|"
        r"Passport[ \t]*(?:No\.?|Number)|ID[ \t]*(?:No\.?|Number)|National Insurance(?:[ \t]*Number)?|"
        r"Social Security(?:[ \t]*Number)?|SSN|Tax[ \t]*ID|Customer[ \t]*(?:No\.?|Number|ID)|"
        r"Employee[ \t]*(?:No\.?|Number|ID))" + KEY_SEP + CODE_VALUE
    ),
    "DATUM": (
        r"(?i:Geburtsdatum|Geburtstag|Geb\.-?Datum|geboren(?:[ \t]+am)?|geb\.|date[ \t]+of[ \t]+birth|DOB|"
        r"born(?:[ \t]+on)?|Jahrgang)"
        rf"[ \t:,]*(?:\r?\n[ \t]*)?(?P<value>{DATE}|(?<=Jahrgang )(?:19|20)\d{{2}})(?![\d])"
    ),
    "KONTO": (
        r"(?i:Kontonummer|Konto-?Nr\.?|Kto\.?-?Nr\.?|Postkonto|PC-Konto|Postcheckkonto|Account[ \t]*(?:No\.?|Number))"
        r"[ \t:#]*(?P<value>\d(?:[ \t.-]?\d){4,23})(?![\d])"
    ),
    "GESUNDHEIT": (
        r"(?i:Hauptdiagnose|Nebendiagnosen?|Diagnosen?|Diagnosis|Diagnoses|Befund|Medikation|Medikamente|"
        r"Medication|Vorerkrankungen|Medical history|ICD-?10)"
        r"[ \t]*:[ \t]*(?P<value>[^\r\n;]{3,180}[^\r\n;.,\s])"
    ),
    "FINANZEN": (
        r"(?i:Bruttolohn|Nettolohn|Monatslohn|Jahreslohn|Gehalt|Einkommen|Vermögen|Salary|Gross pay|Net pay|Income)"
        r"[ \t]*:[ \t]*(?P<value>(?:CHF|EUR|USD|GBP|Fr\.|[€£$])?[ \t]*"
        r"\d(?:[\d'’., \t]*\d)?(?:[.,]-{1,2})?(?:[ \t]*(?:CHF|EUR|USD|GBP|[€£$]))?)"
    ),
    "ADRESSE": (
        # Strassenname mit Hausnummer, optional gefolgt von Postleitzahl und Ort.
        rf"(?<![\w-])(?:(?:{UP}[\w'’.-]*[ \t]+){{0,2}}{UP}[\w'’.-]*?(?i:strasse|straße|str\.|weg|gasse|platz|allee|"
        r"ring|ufer|quai|steig|stieg|damm|chaussee|pfad|graben|halde|rain|matte)"
        rf"|(?:{UP}{LETTER}+[ \t]+)?(?i:Strasse|Straße|Weg|Gasse|Platz|Allee|Ring|Quai)"
        rf"|(?:Rue|Avenue|Av\.|Chemin|Ch\.|Route|Rte\.|Place|Pl\.|Boulevard|Bd\.|Via|Viale|Piazza|Corso|Vicolo|Quai)"
        rf"[ \t]+(?:(?:de|du|des|de la|de l'|d'|la|le|l'|dei|del|della)[ \t']*)?{NAME}(?:[ \t]+{NAME})?)"
        r"[ \t]+\d{1,4}(?:[ \t]?[a-zA-Z](?![\w]))?(?:[-/]\d{1,4}[a-z]?)?"
        rf"(?:[ \t]*(?:,[ \t]*|\r?\n[ \t]*)(?:(?:CH|D|DE|A|AT|FL|LI|F)-)?\d{{4,5}}[ \t]+{PLACE})?"
        # Englische Adressen.
        rf"|(?<![\w])\d{{1,5}}[ \t]+(?:{NAME}[ \t]+){{1,3}}(?:Street|St\.|Road|Rd\.|Avenue|Ave\.|Lane|Ln\.|Drive|"
        r"Boulevard|Blvd\.|Court|Ct\.|Close|Way|Place|Square|Terrace|Crescent|Gardens|Row|Hill|Park)(?![\w])"
        # Postleitzahl mit Ort als eigene Zeile oder mit Länderkennung.
        rf"|(?m:^[ \t]*(?:(?:CH|D|DE|A|AT|FL|LI|F)-)?\d{{4,5}}[ \t]+{PLACE}(?=[ \t]*(?:,[^\n]*)?$))"
        rf"|(?<![\w-])(?:CH|D|DE|A|AT|FL|LI)-\d{{4,5}}[ \t]+{PLACE}"
        rf"|(?:(?<=[ \t]in[ \t])|(?<=^in[ \t])|(?<=,[ \t]))[1-9]\d{{3}}[ \t]+{PLACE}"
        r"(?=[ \t]*(?:[,.;)\n]|$|[ \t][a-zäöü]))"
        r"|(?<![\w])(?i:Postfach|Case postale|Casella postale|P\.?[ \t]?O\.?[ \t]?Box)[ \t]*\d{1,6}(?![\d])"
    ),
    "UID": r"(?<![\w])CHE[- .]?\d{3}[. ]?\d{3}[. ]?\d{3}(?:[ \t]*(?:MWST|TVA|IVA|HR))?(?![\d])",
    "BIC": r"(?i:BIC|SWIFT(?:-Code)?)[ \t]*[:#]?[ \t]*(?P<value>[A-Z]{6}[A-Z0-9]{2}(?:[A-Z0-9]{3})?)(?![\w])",
    "MANDAT": r"(?i:Mandatsnummer|Mandats-?Nr\.?|Mandat[ \t]+Nr\.?|Matter[ \t]+(?:No\.?|Number|ID))" + KEY_SEP + CODE_VALUE,
    "VERTRAG": r"(?i:Vertragsnummer|Vertrags-?Nr\.?|Contract[ \t]+(?:No\.?|Number|ID))" + KEY_SEP + CODE_VALUE,
    "POLICE": r"(?i:Policen-?Nr\.?|Policennummer|Police[ \t]+Nr\.?|Versicherungspolice|Policy[ \t]+(?:No\.?|Number))" + KEY_SEP + CODE_VALUE,
    "REGISTER": (
        r"(?i:Registernummer|Handelsregisternummer|Firmennummer|Trade Register No\.?|Register No\.?|"
        r"Company (?:No\.?|Number))[ \t]*[:#]?[ \t]*(?P<value>(?:HR[AB][ \t]+)?" + CODE_TOKEN + ")"
    ),
    "KENNZEICHEN": (
        r"(?i:Kontrollschild|Kennzeichen|Autonummer|License plate|Registration plate)[ \t]*[:#]?[ \t]*"
        r"(?P<value>[A-Z]{1,3}[ \t-]+\d{1,7}[A-Z]?|[A-Z]{1,3}-[A-Z]{1,2}[ \t]?\d{1,4}[A-Z]?)(?![\w])"
    ),
    "PLZ": r"(?i:PLZ|Postleitzahl|ZIP(?: code)?)[ \t]*[:#]?[ \t]*(?P<value>\d{4,6})(?![\d])",
}
RULES = {category: re.compile(pattern) for category, pattern in PATTERNS.items()}

COURTS = (
    "Bundesgericht|Bundesverwaltungsgericht|Bundesstrafgericht|Bundespatentgericht|Kantonsgericht|Obergericht|"
    "Bezirksgericht|Regionalgericht|Verwaltungsgericht|Handelsgericht|Arbeitsgericht|Mietgericht|"
    "Sozialversicherungsgericht|Versicherungsgericht|Strafgericht|Zivilgericht|Jugendgericht|Kreisgericht|"
    "Amtsgericht|Landgericht|Oberlandesgericht|Friedensrichteramt|Schlichtungsbehörde|Steuerrekursgericht|"
    "Appellationsgericht|Kassationsgericht|Zwangsmassnahmengericht|Tribunal cantonal|Tribunal d'arrondissement|"
    "Tribunale d'appello|Tribunale"
)
AUTHORITIES = (
    "Staatsanwaltschaft|Jugendanwaltschaft|Oberstaatsanwaltschaft|Betreibungsamt|Konkursamt|Migrationsamt|"
    "Einwohnerkontrolle|Einwohneramt|Einwohnerdienste|Steueramt|Steuerverwaltung|Sozialamt|Sozialdienste?|KESB|"
    "Kindes- und Erwachsenenschutzbehörde|Grundbuchamt|Handelsregisteramt|Strassenverkehrsamt|Stadtpolizei|"
    "Kantonspolizei|Gemeindeverwaltung|Stadtverwaltung|Statthalteramt|Regierungsstatthalteramt|Polizeiposten|"
    "Gemeinderat|Stadtrat|Regierungsrat|Arbeitslosenkasse|Ausgleichskasse|IV-Stelle|Zivilstandsamt"
)
LEGAL_FORMS = (
    r"AG|GmbH|SA|Sàrl|S\.A\.|S\.à[ \t]?r\.l\.|KG|OHG|GbR|eG|e\.[ \t]?V\.|Ltd\.?|Limited|LLC|LLP|Inc\.?|"
    r"Corp\.?|Corporation|plc|PLC|S\.p\.A\.|SpA|Sagl|SE|Genossenschaft|Stiftung|Holding"
)
CORP_TOKEN = rf"(?!(?:{LEGAL_FORMS})(?![\w]))(?:{NAME}|[A-Z0-9][A-Z0-9]{{1,6}}(?![a-z]))"
CONTEXT_PATTERNS = {
    "GERICHT": (
        rf"(?<![\w-])(?:{COURTS})[ \t]+(?:(?:des[ \t]+Kantons|der[ \t]+Stadt|des[ \t]+Bezirks?|von|in|de|du|di)[ \t]+)?"
        rf"(?:{PLACE_PREFIX}[ \t]+)?{NAME}"
    ),
    "BEHOERDE": (
        rf"(?<![\w-])(?:{AUTHORITIES})[ \t]+(?:(?:des[ \t]+Kantons|der[ \t]+Stadt|der[ \t]+Gemeinde|des[ \t]+Bezirks?|"
        rf"von|in)[ \t]+)?(?:{PLACE_PREFIX}[ \t]+)?{NAME}"
    ),
    "FIRMA": (
        rf"(?<![\w-])(?:{CORP_TOKEN}[ \t]+(?:(?:&|und|and|\+)[ \t]+)?){{0,3}}{CORP_TOKEN}"
        rf"(?:[ \t]*,)?[ \t]+(?:{LEGAL_FORMS})(?:[ \t]+&[ \t]+Co\.?(?:[ \t]+KG)?)?(?![\w])"
    ),
    "GEMEINDE": rf"(?i:Gemeinde|Wohngemeinde|Heimatort|Bürgerort|City|Municipality|Town)[ \t]*:[ \t]*(?P<value>{PLACE})",
    "KANTON": rf"(?<![\w])(?:Kanton|Kantons|Canton)[ \t]+(?P<value>{NAME}(?:-{NAME})?)",
    "LAND": rf"(?i:Staatsangehörigkeit|Staatsbürgerschaft|Nationalität|Herkunftsland|Nationality|Citizenship)[ \t]*:[ \t]*(?P<value>{NAME}(?:[ \t]+{NAME}){{0,2}})",
    "ORT": rf"(?i:Geburtsort|Wohnort|Wohnsitz|Place of birth|Residence)[ \t]*:[ \t]*(?P<value>{PLACE})",
}
CONTEXT_RULES = {name: re.compile(rule) for name, rule in CONTEXT_PATTERNS.items()}

HONORIFIC = (
    r"(?i:Herrn?|Frau|Fräulein|Mr\.?|Mrs\.?|Ms\.?|Miss|Mx\.?|Monsieur|Madame|Mme\.?|Signora|Signor|Sig\.(?:ra)?|"
    r"gez\.|sig\.)"
)
ROLES = (
    r"(?i:Mandant(?:in)?|Klient(?:in)?|Kläger(?:in)?|Beklagte[rn]?|Zeug(?:e|in)|Beschwerdeführer(?:in)?|"
    r"Beschwerdegegner(?:in)?|Gesuchsteller(?:in)?|Gesuchsgegner(?:in)?|Berufungskläger(?:in)?|"
    r"Berufungsbeklagte[rn]?|Beschuldigte[rn]?|Geschädigte[rn]?|Privatkläger(?:in)?|Arbeitnehmer(?:in)?|"
    r"Arbeitgeber(?:in)?|Vermieter(?:in)?|Mieter(?:in)?|Schuldner(?:in)?|Gläubiger(?:in)?|Erblasser(?:in)?|"
    r"Ehemann|Ehefrau|Patient(?:in)?|Versicherte[rn]?|Ansprechperson|Kontaktperson|Sachbearbeiter(?:in)?|"
    r"Client|Claimant|Plaintiff|Defendant|Respondent|Applicant|Appellant|Witness|Employee|Employer|Tenant|"
    r"Landlord|Debtor|Creditor|Contact|Name|Vorname|Nachname|Familienname)"
)
ACADEMIC = r"(?:Dr\.|Prof\.|PD|med\.|iur\.|phil\.|rer\.|nat\.|pol\.|oec\.|lic\.|dipl\.|Dipl\.|Ing\.|MLaw|BLaw|LL\.M\.|MBA)"
PROFESSIONS = r"(?:Rechtsanwalt|Rechtsanwältin|Fürsprecher(?:in)?|Notar(?:in)?|Advokat(?:in)?|RA|Dr\.|Prof\.)"
TITLED = re.compile(
    rf"(?<![\w])(?:{HONORIFIC}[ \t]+|{ROLES}[ \t]*:[ \t]*|{PROFESSIONS}[ \t]+(?=(?:{ACADEMIC}[ \t]+)*{UP}))"
    rf"(?:{ACADEMIC}[ \t]+)*"
    rf"(?P<value>{NAME}(?:[ \t]+(?:{PARTICLE}[ \t]+)*{NAME}|[ \t]+{UP}\.(?=[ \t]+{UP})){{0,3}})"
)
CITATIONS = re.compile(
    r"(?<![\w])(?:Art\.?[ \t]*\d+[a-z]?(?:[ \t]+(?:Abs\.?|lit\.?|Ziff\.?|al\.|let\.|para\.?)[ \t]*[\da-z]+)*"
    r"[ \t]+(?:[A-Z][A-Za-z]{1,7}|SR[ \t]+\d[\d.]*)"
    r"|BGE[ \t]+\d{2,3}[ \t]+[IVX]+[ \t]+\d+|SR[ \t]+\d{1,3}(?:\.\d+)+|BBl[ \t]+\d{4}[ \t]+\d+|"
    r"AS[ \t]+\d{4}[ \t]+\d+|E\.[ \t]*\d+(?:\.\d+)*|Erw\.[ \t]*\d+(?:\.\d+)*|Rz\.[ \t]*\d+|N[ \t]+\d+)(?![\w])"
)

# Wörter, die in Akten häufig gross geschrieben sind, aber keine identifizierenden Angaben darstellen.
STOP_WORDS = frozenset(normalize(word) for word in """
der die das den dem des ein eine einer eines einem einen und oder sowie mit von vom zu zur zum im in am an auf
aus bei für gegen nach seit über unter vor durch ohne um bis als auch nicht noch nur so wie wo wenn dass ob
the a an and or of to in on at by for with from into upon under over against without within between per via
herr herrn frau fräulein dr prof mr mrs ms miss sir madame monsieur
kläger klägerin klägers beklagte beklagter beklagten beschwerdeführer beschwerdeführerin beschwerdegegner
beschwerdegegnerin gesuchsteller gesuchstellerin gesuchsgegner gesuchsgegnerin berufungskläger berufungsklägerin
berufungsbeklagte berufungsbeklagter beschuldigte beschuldigter geschädigte geschädigter privatkläger
privatklägerin vorinstanz partei parteien gericht gerichts gerichte richter richterin gerichtsschreiber
gerichtsschreiberin präsident präsidentin vizepräsident rechtsanwalt rechtsanwältin anwalt anwältin
rechtsvertreter rechtsvertreterin vertreter vertreterin mandant mandantin klient klientin zeuge zeugin
staatsanwaltschaft staatsanwalt staatsanwältin behörde behörden amt kanton kantons gemeinde stadt bund schweiz
eidgenossenschaft schweizerische bundesrat regierungsrat obergericht bundesgericht kantonsgericht bezirksgericht
art abs lit ziff erw bge zgb or stgb zpo stpo schkg dsg bgg vwvg bv emrk ivg avig ahvg kvg uvg bvg atsg svg
urteil entscheid beschluss verfügung klage beschwerde berufung rekurs einsprache antrag anträge gesuch eingabe
stellungnahme replik duplik vernehmlassung rechtsbegehren sachverhalt erwägungen erwägung dispositiv
begründung kosten gerichtskosten parteientschädigung frist fristen termin verhandlung protokoll beilage
beilagen akten akte dossier schreiben brief vertrag verträge vollmacht rechnung offerte gutachten bericht
seite seiten absatz kapitel ziffer anhang anlage tabelle abbildung inhaltsverzeichnis
montag dienstag mittwoch donnerstag freitag samstag sonntag januar februar märz april mai juni juli august
september oktober november dezember
monday tuesday wednesday thursday friday saturday sunday january february march june july october december
sehr geehrte geehrter geehrten damen herren freundliche freundlichen grüsse grüße grüssen grüßen gruss gruß
beste liebe lieber hochachtungsvoll mfg
court claimant claimants plaintiff plaintiffs defendant defendants respondent respondents applicant appellant
witness witnesses counsel judge tribunal party parties claim claims section article paragraph schedule exhibit
annex appendix agreement contract order judgment judgement decision ruling hearing page dear sincerely regards
yours faithfully truly kind best
ag gmbh sa ltd llc inc plc kg co corp
iban bic swift ahv mwst uid e-mail email tel telefon fax natel mobile handy adresse address
klageschrift klageantwort berufungsschrift beschwerdeschrift rechtsschrift eingabe schadenersatz genugtuung
unterhalt scheidung trennung vereinbarung kündigung mahnung betreibung zahlungsbefehl rechtsöffnung konkurs
sachverhalt rechtliches beweismittel beweis beweise beilagenverzeichnis zusammenfassung einleitung
antwort anfrage mitteilung nachricht brief kopie rechnung quittung bestätigung unterlagen notiz aktennotiz
protokollauszug auszug entwurf version anlage beilage betreff betrifft bezug referenz datum ort zeichen
hiermit hierbei hiervon hierzu daher deshalb jedoch zudem sodann ferner gleichzeitig vorliegend insbesondere
unterschrift unterschriften unterzeichnet unterzeichnete unterzeichner vollmacht vollmachten stempel
zivilkammer strafkammer kammer abteilung senat sektion einzelrichter einzelrichterin spruchkörper
mieter mieterin mieterinnen vermieter vermieterin vermieterinnen mietzins mietzinse mietzinses miete mietvertrag
arbeitgeber arbeitgeberin arbeitnehmer arbeitnehmerin versicherer versicherung versicherte versicherter
gläubiger gläubigerin schuldner schuldnerin erbe erbin erben ehemann ehefrau ehegatte ehegattin kind kinder
vater mutter sohn tochter bruder schwester eltern
wohnung liegenschaft grundstück fahrzeug konto lohn rente prämie zins zinsen betrag summe franken
hearing claim monday tuesday wednesday thursday friday counsel confirmed letter reference
""".split())
# Typische Endungen von Sachbegriffen. Bewusst ohne -ung, -er oder -mann, die auch in Familiennamen vorkommen.
NOUN_ENDINGS = ("schrift", "schaft", "heit", "keit", "tion", "ität", "nis", "recht", "gericht", "vertrag", "klage",
                "antrag", "verfahren", "urteil", "entscheid", "ersatz", "pflicht", "gesetz", "verordnung", "beschluss")
COMMON_TAIL = frozenset(normalize(word) for word in """
beschwerde klage antrag berufung einsprache rekurs stellungnahme gesuch eingabe vollmacht rechtsbegehren schreiben
vertrag urteil entscheid verfügung gutachten akten akte partei anwalt recht rechte rechtsmittel kosten frist termin
zeuge zeugin strafanzeige anzeige strafantrag unterschrift erklärung aussage aussagen bericht schaden forderung
zahlung betrag lohn miete wohnung haus firma gesellschaft arbeitgeber arbeitnehmer erhoben eingereicht teilte
mitgeteilt hat ist wurde sowie gemäss gemäß vom am
""".split())
TRAILING_DOT = frozenset(normalize(word) for word in "inc ltd co corp s.a s.p.a e.v jr sr st bros".split())
PUNCTUATION = "\"'„“”‚‘’«»‹›()[]{}<>,;:!?·•*_|/\\"
TOKEN = re.compile(r"[\w­​﻿]+|[^\w\s]", re.UNICODE)

STRONG = {"Muster", "Anrede", "Namensmuster", "Rechtskontext", "Fallzuordnung", "Eigener Begriff", "Textauswahl",
          "Glossar"}
# Kleingeschriebene Wörter, die innerhalb eines Organisationsnamens vorkommen dürfen.
CONNECTORS = frozenset("und and & + of de des du der die das für fur the la le les di da del della e y et zu am an im".split())
ROMAN = re.compile(r"^(?:[IVX]{1,5})\.?$")
INSTITUTION_WORDS = ("gericht", "amt", "behörde", "behoerde", "departement", "ministerium", "bundes", "kanton",
                     "gemeinde", "staatsanwaltschaft", "polizei", "verwaltung", "kammer", "parlament", "rat ",
                     "court", "tribunal", "ministry", "department", "office of", "council", "authority")
ENTITY_TYPES = {"PER": "PERSON", "PERSON": "PERSON", "ORG": "ORG", "LOC": "ORT", "GPE": "ORT", "FAC": "ORT"}
NAMED = {"PERSON", "ORG", "ORT", "FIRMA", "GERICHT", "BEHOERDE", "GEMEINDE", "KANTON", "LAND"}
PIPELINES = {"de": "de_core_news_sm", "en": "en_core_web_sm"}
LANGUAGE_CUES = {
    "de": frozenset("der die das den dem ein eine ist sind wurde werden und oder mit nach für aus bei dass "
                    "dieser dieses sowie gemäss gemäß nicht beim durch zum zur gegen".split()),
    "en": frozenset("the this these that was were shall will with which and into from of has have "
                    "are for under pursuant upon whereas not but against such before without".split()),
}
FAMILIES = {
    **{kind: "ORG" for kind in ("GERICHT", "BEHOERDE", "FIRMA")},
    **{kind: "ORT" for kind in ("GEMEINDE", "KANTON", "LAND")},
}
# Bei gleich starken, überlappenden Mustern gewinnt die spezifischere Kategorie.
PRIORITY = {category: rank for rank, category in enumerate((
    "EMAIL", "URL", "IBAN", "AHV", "UID", "BIC", "AKTE", "MANDAT", "VERTRAG", "POLICE", "REGISTER", "KENNZEICHEN",
    "KONTO", "ID", "DATUM", "TEL", "PLZ", "ADRESSE", "GESUNDHEIT", "FINANZEN", "GERICHT", "BEHOERDE", "FIRMA",
    "PERSON", "GEMEINDE", "KANTON", "LAND", "ORT", "ORG", "BEGRIFF",
))}
STRUCTURED = {"EMAIL", "URL", "IBAN", "AHV", "UID", "BIC", "TEL", "AKTE", "ID", "DATUM", "KONTO", "MANDAT",
              "VERTRAG", "POLICE", "REGISTER", "KENNZEICHEN", "PLZ", "FINANZEN"}
OCR_DIGITS = str.maketrans({"O": "0", "o": "0", "D": "0", "Q": "0", "I": "1", "l": "1", "|": "1", "i": "1",
                            "S": "5", "s": "5", "B": "8", "Z": "2", "z": "2", "G": "6", "g": "9"})
DATE_LIKE = re.compile(r"\d{1,2}\.\d{1,2}\.\d{2,4}|\d{1,2}:\d{2}")
TEXT_CHANGES = re.compile(
    rf"(?P<wrap>[-‐‑­])[ \t]*\r?\n[ \t]*(?={LETTER})"
    r"|[­​﻿\u00a0\u2007\u202f\u2010\u2011\ufb00-\ufb06]"
)
HARD_PREFIXES = {"al", "el", "ibn", "bin"}


class AnalysisText:
    """Gleicht typografische Varianten aus und bewahrt die Positionsabbildung zur Seite."""

    def __init__(self, text):
        self.source = self.text = text
        self.positions = None
        if not TEXT_CHANGES.search(text):
            return
        pieces, positions = [], []
        cursor = 0
        for match in TEXT_CHANGES.finditer(text):
            start, end = match.span()
            character = text[start]
            if match["wrap"]:
                if not start or not text[start - 1].isalpha():
                    continue
                prefix = re.search(rf"{LETTER}+$", text[max(0, start - 5):start])
                suffix = re.match(LETTER + "+", text[end:])
                removable = (
                    character != "‑" and text[end].islower()
                    and (not prefix or prefix[0].lower() not in HARD_PREFIXES)
                    and suffix[0].lower() not in PARTICLES
                )
                replacement = "" if character == "­" or removable else "-"
            elif character in "­​﻿":
                replacement = ""
            elif character in "‐‑":
                replacement = "-"
            else:
                replacement = unicodedata.normalize("NFKC", character)
            pieces.extend((text[cursor:start], replacement))
            positions.extend(range(cursor, start))
            positions.extend([start] * len(replacement))
            cursor = end
        if cursor:
            self.text = "".join((*pieces, text[cursor:]))
            positions.extend(range(cursor, len(text)))
            self.positions = positions

    def project(self, hit):
        if self.positions is None:
            return hit
        start, end = self.positions[hit.start], self.positions[hit.end - 1] + 1
        value = self.text[hit.start:hit.end]
        return replace(hit, start=start, end=end, canonical=value if value != self.source[start:end] else "")


# ---------------------------------------------------------------------------
# Prüfregeln
# ---------------------------------------------------------------------------

def iban_valid(value):
    compact = re.sub(r"\s", "", value).upper()
    if not 15 <= len(compact) <= 34 or not compact[:2].isalpha() or not compact[2:4].isdigit():
        return False
    rotated = compact[4:] + compact[:4]
    try:
        number = "".join(str(int(char, 36)) for char in rotated)
    except ValueError:
        return False
    return int(number) % 97 == 1


def valid(category, match, value):
    if category == "IBAN" and match.groupdict().get("generic"):
        return iban_valid(value)
    if category == "TEL":
        digits = sum(char.isdigit() for char in value)
        if not 7 <= digits <= 15 or DATE_LIKE.search(value):
            return False
        before = match.string[max(0, match.start() - 8):match.start()]
        return not re.search(r"(?i:Art\.?|Rz\.?|N\.?|S\.|Nr\.?|BGE|SR|Ziff\.?)[ \t]*$", before)
    if category in ("AKTE", "ID", "MANDAT", "VERTRAG", "POLICE", "REGISTER"):
        return any(char.isdigit() for char in value) and not CITATIONS.fullmatch(value.strip())
    return True


# ---------------------------------------------------------------------------
# Zuschnitt auf die eigentliche Angabe
# ---------------------------------------------------------------------------

HONORIFIC_WORDS = frozenset(normalize(word) for word in """
herr herrn frau fräulein dr dr. prof prof. pd med. iur. phil. rer. nat. pol. oec. lic. dipl. ing. mlaw blaw ll.m.
mba mr mr. mrs mrs. ms ms. miss mx mx. sir dame monsieur madame mme mme. signora signor sig. sig.ra gez. sig.
rechtsanwalt rechtsanwältin fürsprecher fürsprecherin notar notarin advokat advokatin ra
""".split())
LEADING_STOP = frozenset(normalize(word) for word in """
der die das den dem des ein eine einer eines einem einen und oder sowie mit von vom zu zur zum im in am an auf aus
bei für gegen nach seit über unter vor durch ohne um bis als auch laut gemäss gemäß via the a an and or of to on at
by for with from into upon under over against without within between per kanzlei firma unternehmen gesellschaft
company arbeitgeberin arbeitgeber mandantin mandant vermieterin vermieter herr herrn frau mr mrs ms
""".split())


def word_char(char):
    return char.isalnum() or char in "­​"


def tokens(text, start, end):
    return [(match.start() + start, match.end() + start) for match in re.finditer(r"\S+", text[start:end])]


def trim(text, start, end, category):
    """Schneidet einen Treffer auf ganze Wörter und genau auf den sensiblen Wert zu."""
    if start >= end:
        return start, end
    if category not in ("EMAIL", "URL", "IBAN", "AHV", "UID", "TEL"):
        while start > 0 and word_char(text[start - 1]) and word_char(text[start]):
            start -= 1
        while end < len(text) and word_char(text[end - 1]) and word_char(text[end]):
            end += 1
    while start < end and (text[start].isspace() or text[start] in PUNCTUATION):
        start += 1
    while end > start and (text[end - 1].isspace() or text[end - 1] in PUNCTUATION):
        end -= 1
    if end > start and text[end - 1] in ".-–":
        word = text[start:end].split()[-1] if text[start:end].split() else ""
        keep = (category in NAMED and (normalize(word.rstrip(".")) in TRAILING_DOT
                                       or re.fullmatch(rf"{UP}\.", word) or word.count(".") > 1))
        if not keep and category not in ("URL",):
            end -= 1
            while end > start and text[end - 1].isspace():
                end -= 1
    if category in NAMED:
        # Possessiv im Englischen gehört nicht zum Namen.
        possessive = re.search(r"['’]s?$", text[start:end])
        if possessive and end - start > 3:
            end -= len(possessive.group())
        parts = tokens(text, start, end)
        while len(parts) > 1 and (normalize(text[slice(*parts[0])]) in HONORIFIC_WORDS or
                                  normalize(text[slice(*parts[0])]) in LEADING_STOP or
                                  category == "PERSON" and normalize(text[slice(*parts[0])]) in STOP_WORDS):
            parts.pop(0)
        while len(parts) > 1 and (normalize(text[slice(*parts[-1])].rstrip(".,")) in COMMON_TAIL
                                  or normalize(text[slice(*parts[-1])].rstrip(".,")) in LEADING_STOP
                                  or text[parts[-1][0]].islower() and category == "PERSON"):
            parts.pop()
        if category == "PERSON":
            # Ein Name beginnt nicht mit einem klein geschriebenen Wort oder einem Sachbegriff.
            while len(parts) > 1 and (text[parts[0][0]].islower() and normalize(text[slice(*parts[0])]) not in PARTICLES
                                      or normalize(text[slice(*parts[0])]) in STOP_WORDS):
                parts.pop(0)
        if parts:
            start, end = parts[0][0], parts[-1][1]
            while end > start and text[end - 1] in ",;:":
                end -= 1
            possessive = re.search(r"['’]s?$", text[start:end])
            if possessive and end - start > 3:
                end -= len(possessive.group())
    return start, end


def extend_compound(text, start, end, category):
    """Ergänzt Doppelnamen wie Weber-Meier und verbundene Ortsnamen."""
    if category not in ("PERSON", "ORG", "ORT", "FIRMA"):
        return start, end
    while True:
        tail = re.match(rf"-{UP}{LETTER}+", text[end:end + 40])
        if not tail:
            break
        end += tail.end()
    while True:
        head = re.search(rf"(?<![\w-]){UP}{LETTER}+-$", text[max(0, start - 40):start])
        if not head:
            break
        start -= len(head.group())
    return start, end


def acceptable(text, start, end, category, source):
    value = text[start:end]
    if end - start < 2 or not any(char.isalnum() for char in value):
        return False
    if not source.startswith("Modell"):
        return True
    words = [normalize(word.strip(".,;:")) for word in value.split()]
    if not any(char.isupper() for char in value) or len(words) > 6:
        return False
    if all(word in STOP_WORDS or word in HONORIFIC_WORDS or not word for word in words):
        return False
    if normalize(value) in STOP_WORDS or sum(char.isdigit() for char in value) > len(value) / 3:
        return False
    if re.fullmatch(r"[A-ZÄÖÜ]{1,3}\.?", value.strip()):
        return False
    if category == "PERSON" and len(words) == 1 and words[0].endswith(NOUN_ENDINGS):
        return False
    raw = value.split()
    if value[:1].isdigit() and category in ("PERSON", "ORT"):
        return False
    if category == "PERSON":
        # Namen bestehen aus gross geschriebenen Teilen, Partikeln und Initialen.
        if any(ROMAN.match(part) for part in raw) or len(raw) > 4:
            return False
        if any(part[:1].islower() and normalize(part) not in PARTICLES for part in raw):
            return False
        if any(word in STOP_WORDS or word.endswith(NOUN_ENDINGS) for word in words[1:]):
            return False
    elif category in ("ORG", "ORT", "FIRMA"):
        if any(part[:1].islower() and normalize(part.strip(".,")) not in CONNECTORS for part in raw):
            return False
    return not CITATIONS.fullmatch(value.strip())


def refine(text, hits):
    """Schneidet Treffer zu, verwirft unbrauchbare Werte, vereint Namensteile und löst Überschneidungen auf."""
    refined = []
    for hit in hits:
        for start, end in split_names(text, hit):
            start, end = trim(text, start, end, hit.category)
            start, end = extend_compound(text, start, end, hit.category)
            if acceptable(text, start, end, hit.category, hit.source):
                refined.append(Hit(start, end, hit.category, hit.source, hit.scope, hit.conflict))
    refined = merge_adjacent(text, refined)
    return resolve_overlaps(refined)


NAME_SEPARATOR = re.compile(r"[ \t]*(?:[,;/|·•]|\r?\n|[ \t](?:und|and|sowie|oder|or|u\.|&|\+|gegen|vs\.?)[ \t])[ \t]*")


def split_names(text, hit):
    """Trennt Personen, die ein Treffer nebeneinander erfasst (Aufzählung, Tabellenzeile, Zeilenumbruch)."""
    start, end = hit.start, hit.end
    if hit.category not in ("PERSON", "ORT") or hit.source in ("Textauswahl", "Treffergrenze", "Glossar"):
        if hit.source.startswith("Modell") and "\n" in text[start:end]:
            head = text[start:end].split("\n", 1)[0]
            if len(head.split()) >= 2:
                end = start + len(head)
        return [(start, end)]
    value = text[start:end]
    # «Weber, Anna» ist eine einzige Person in umgekehrter Reihenfolge.
    if re.fullmatch(rf"[ \t]*{NAME}[ \t]*,[ \t]*{NAME}(?:[ \t]+{NAME})?[ \t]*", value) and is_first_name(
            value.split(",", 1)[1].split()[0]):
        return [(start, end)]
    pieces, cursor = [], 0
    for match in NAME_SEPARATOR.finditer(value):
        if "\r\n" in match.group() and len(value[cursor:match.start()].split()) < 2:
            # Ein Zeilenumbruch nach dem Vornamen trennt keine Personen («Hans⏎Mueller»).
            continue
        if match.start() > cursor:
            pieces.append((cursor, match.start()))
        cursor = match.end()
    if cursor < len(value):
        pieces.append((cursor, len(value)))
    result = []
    for left, right in pieces:
        result.extend(split_by_first_names(text, start + left, start + right))
    return result or [(start, end)]


def split_by_first_names(text, start, end):
    """Teilt «Anna Weber Hans Müller» an einem Vornamen, der auf einen vollständigen Namen folgt."""
    parts = tokens(text, start, end)
    if len(parts) < 4:
        return [(start, end)]
    cuts = [0]
    for index in range(2, len(parts) - 1):
        word = text[slice(*parts[index])]
        previous = text[slice(*parts[index - 1])]
        if is_first_name(word) and not is_first_name(previous) and index - cuts[-1] >= 2:
            cuts.append(index)
    cuts.append(len(parts))
    return [(parts[left][0], parts[right - 1][1]) for left, right in zip(cuts, cuts[1:])]


def family(category):
    return FAMILIES.get(category, category)


def merge_adjacent(text, hits):
    hits = sorted(hits, key=lambda hit: (hit.start, hit.end))
    result = []
    for hit in hits:
        if result:
            previous = result[-1]
            gap = text[previous.end:hit.start]
            # Nur Namensteile einer Person verbinden: ein Teil ist ein einzelnes Wort, der Abstand ist ein
            # Leerzeichen, ein Partikel oder eine Initiale. Zwei vollständige Namen bleiben getrennt.
            single = len(text[previous.start:previous.end].split()) == 1 or len(text[hit.start:hit.end].split()) == 1
            joinable = (
                previous.category == hit.category == "PERSON" and not previous.scope and not hit.scope
                and previous.source.startswith("Modell") == hit.source.startswith("Modell") and single
                and len(text[previous.start:hit.end].split()) <= 4
                and not (is_first_name(text[hit.start:hit.end].split()[0])
                         and len(text[previous.start:previous.end].split()) >= 2)
                and (re.fullmatch(r"[ \t]", gap)
                     or re.fullmatch(rf"[ \t]+(?:{PARTICLE}[ \t]+)+|[ \t]+{UP}\.[ \t]+", gap))
            )
            if joinable and hit.start >= previous.end:
                result[-1] = Hit(previous.start, hit.end, previous.category, previous.source)
                continue
        result.append(hit)
    return result


def strength(hit):
    return 6 if hit.source in STRONG else 2 if hit.source.startswith("Modell") else 1


def resolve_overlaps(hits):
    ordered = sorted(set(hits), key=lambda hit: (hit.start, -hit.end, -strength(hit),
                                                PRIORITY.get(hit.category, 99), hit.source,
                                                hit.scope, hit.conflict, hit.canonical))
    finished, active = [], []
    for hit in ordered:
        remaining = []
        for other in active:
            (remaining if other.end > hit.start else finished).append(other)
        active = remaining
        clash = [other for other in active if other.start < hit.end]
        if not clash:
            active.append(hit)
            continue
        if any(other.scope or other.source in ("Textauswahl", "Glossar") for other in clash + [hit]):
            # Bewusst gesetzte Stellen bleiben unverändert erhalten.
            active.append(hit)
            continue
        replace_all = True
        for other in clash:
            mine = (strength(hit), hit.end - hit.start, -PRIORITY.get(hit.category, 99))
            theirs = (strength(other), other.end - other.start, -PRIORITY.get(other.category, 99))
            inside = other.start <= hit.start and hit.end <= other.end
            if inside and theirs[0] >= mine[0]:
                replace_all = False
            elif mine <= theirs and not (hit.start < other.start or hit.end > other.end):
                replace_all = False
            elif mine <= theirs:
                # Teilweise Überschneidung: der stärkere Treffer erhält die gemeinsame Ausdehnung.
                active.remove(other)
                active.append(Hit(min(other.start, hit.start), max(other.end, hit.end), other.category,
                                  other.source))
                replace_all = False
        if replace_all:
            for other in clash:
                if other in active:
                    active.remove(other)
            active.append(hit)
    return sorted(set(finished + active), key=lambda hit: (hit.start, hit.end, hit.category))


# ---------------------------------------------------------------------------
# Erkennung
# ---------------------------------------------------------------------------

def model_languages(text, requested):
    """Wählt die Sprachmodelle. Ein Modell der falschen Sprache erzeugt viele Fehltreffer, daher nur bei
    deutlichem Anteil beider Sprachen beide Modelle."""
    if requested != "auto":
        return (requested,)
    words = re.findall(r"[^\W\d_]+", text.casefold())
    scores = {code: sum(word in cues for word in words) for code, cues in LANGUAGE_CUES.items()}
    dominant = "en" if scores["en"] > scores["de"] else "de"
    other = "de" if dominant == "en" else "en"
    if scores[other] >= 3 and scores[other] >= 0.3 * scores[dominant]:
        return (dominant, other)
    return (dominant,)


def digit_view(text):
    """Liest Buchstaben, die die OCR in Zahlenfolgen häufig verwechselt, als Ziffern; Positionen bleiben gleich."""
    def repair(match):
        token = match.group()
        alnum = [char for char in token if char.isalnum()]
        digits = sum(char.isdigit() for char in alnum)
        if len(alnum) >= 4 and digits >= max(3, len(alnum) * 0.5):
            return token[:2] + token[2:].translate(OCR_DIGITS) if token[:2].isalpha() else token.translate(OCR_DIGITS)
        return token
    return re.sub(r"\S+", repair, text)


def pattern_hits(text, ocr=False, scope=PERSONAL):
    result = []
    views = [(text, "Muster")]
    if ocr:
        repaired = digit_view(text)
        if repaired != text:
            views.append((repaired, "Muster"))
    for view, source in views:
        for category, rule in RULES.items():
            for match in rule.finditer(view):
                group = "value" if match.groupdict().get("value") else 0
                start, end = match.span(group)
                if start < end and valid(category, match, view[start:end]):
                    result.append(Hit(start, end, category, source))
    for category, rule in CONTEXT_RULES.items():
        if category in INSTITUTIONAL and scope != EXTENDED:
            continue
        for match in rule.finditer(text):
            start, end = match.span("value" if match.groupdict().get("value") else 0)
            if start < end:
                result.append(Hit(start, end, category, "Rechtskontext"))
    for match in TITLED.finditer(text):
        result.append(Hit(*match.span("value"), "PERSON", "Anrede"))
    result.extend(name_hits(text))
    return result


NAME_WORD = re.compile(rf"{NAME}|{UP}\.")


def surname_like(word):
    value = normalize(word.strip(".,;:"))
    return (len(value) >= 2 and not word.endswith(".") and value not in STOP_WORDS and value not in COMMON_TAIL
            and value not in HONORIFIC_WORDS and not value.endswith(NOUN_ENDINGS) and not ROMAN.match(word))


def name_hits(text):
    """Erkennt «Vorname Nachname», «Vorname Initiale Nachname», «Nachname, Vorname» und Grossschreibung."""
    result = []
    words = [(match.start(), match.end(), match.group()) for match in NAME_WORD.finditer(text)]
    index = 0
    while index < len(words):
        start, end, word = words[index]
        if not is_first_name(word) or normalize(word) in STOP_WORDS:
            index += 1
            continue
        cursor, last = index, None
        while cursor + 1 < len(words):
            gap = text[words[cursor][1]:words[cursor + 1][0]]
            # Ein Zeilenumbruch der Seite (CR LF) darf Vor- und Familiennamen trennen; Tabellenspalten, die die
            # Erkennung als einfachen Zeilenumbruch markiert, dagegen nicht.
            wrapped = re.fullmatch(r"[ \t]*\r\n[ \t]*", gap) and cursor == index
            if not (re.fullmatch(rf"[ \t]|[ \t]+(?:{PARTICLE}[ \t]+)+", gap) or wrapped):
                break
            following = words[cursor + 1][2]
            if following.endswith(".") and len(following) == 2:
                cursor += 1
                continue
            middle = (is_first_name(following) and cursor + 2 < len(words) and cursor - index < 2
                      and surname_like(words[cursor + 2][2])
                      and re.fullmatch(r"[ \t]", text[words[cursor + 1][1]:words[cursor + 2][0]]))
            if middle:
                cursor += 1
                continue
            if surname_like(following):
                last = cursor + 1
            break
        if last is not None:
            result.append(Hit(start, words[last][1], "PERSON", "Namensmuster"))
            index = last + 1
            continue
        index += 1
    for match in re.finditer(rf"(?<![\w-])({NAME})[ \t]*,[ \t]*({NAME})(?![\w-])", text):
        surname, given = match.group(1), match.group(2)
        after = text[match.end():match.end() + 40]
        if (is_first_name(given) and not is_first_name(surname) and surname_like(surname)
                and not re.match(rf"[ \t]+{NAME}", after)):
            result.append(Hit(match.start(), match.end(), "PERSON", "Namensmuster"))
    return result


def built_in_hits(text, ocr=False, scope=PERSONAL):
    view = AnalysisText(text)
    return [view.project(hit) for hit in refine(view.text, pattern_hits(view.text, ocr, scope))]


class Detector:
    def __init__(self):
        from threading import Lock
        self.load_lock = Lock()
        self.models = {}

    def warm_up(self):
        try:
            self.model("de")
        except Exception:
            # Eine fehlende Komponente beim wirklichen Öffnen mit Dateibezug melden.
            pass

    def model(self, language):
        with self.load_lock:
            return self._load(language)

    def _load(self, language):
        if language not in self.models:
            import spacy
            name = PIPELINES[language]
            path = next((RESOURCES / "models" / name).glob(f"{name}-*"), None)
            if path is None:
                raise WorkError("Die Sprachmodelle fehlen. Bitte das vollständige Offline-Paket verwenden.")
            self.models[language] = spacy.load(
                path, exclude=["parser", "tagger", "attribute_ruler", "lemmatizer", "morphologizer", "senter"]
            )
        return self.models[language]

    def scan(self, text, language, ocr=False):
        return self.scan_pages([text], language, [ocr])[0]

    def scan_pages(self, texts, language, ocr=None, scope=PERSONAL, *, independent=False):
        views = [AnalysisText(text) for text in texts]
        texts = [view.text for view in views]
        ocr = list(ocr or [False] * len(texts))
        analyses = [pattern_hits(text, flag, scope) for text, flag in zip(texts, ocr)]
        routes = [model_languages(text, language) for text in texts]
        protected = [refine(text, hits) for text, hits in zip(texts, analyses)]
        # Familiennamen aus sicheren Treffern bestätigen einzelne Namensteile des Sprachmodells.
        citations = [list(CITATIONS.finditer(text)) for text in texts]
        found = [[] for _ in texts]
        for code in PIPELINES:
            # Wiederholte Seiten nur einmal je Modell lesen. Positionen bleiben seitenspezifisch.
            copies = defaultdict(list)
            for index, text in enumerate(texts):
                if text.strip() and code in routes[index]:
                    copies[text].append(index)
            if not copies:
                continue
            items = [(text, indices[0]) for text, indices in copies.items()]
            for document, index in self.model(code).pipe(items, as_tuples=True, batch_size=12):
                for entity in document.ents:
                    category = ENTITY_TYPES.get(entity.label_)
                    if not category or not any(char.isalpha() for char in entity.text):
                        continue
                    start, end = entity.start_char, entity.end_char
                    if any(m.start() < end and m.end() > start for m in citations[index]):
                        continue
                    for destination in copies[texts[index]]:
                        found[destination].append(Hit(start, end, category, f"Modell {code.upper()}"))
        refined = [refine(text, entities) for text, entities in zip(texts, found)]
        per_page = [{normalize(text[hit.start:hit.end].split()[-1]) for hit in (*base, *entities)
                     if hit.category == "PERSON" and len(text[hit.start:hit.end].split()) >= 2}
                    for text, base, entities in zip(texts, protected, refined)]
        surnames = set().union(*per_page)
        results = []
        for index, text in enumerate(texts):
            hits = list(protected[index])
            for entity in refined[index]:
                if not model_entity_wanted(text, entity, scope, per_page[index] if independent else surnames):
                    continue
                overlapping = [hit for hit in hits if hit.start < entity.end and entity.start < hit.end]
                if not overlapping:
                    hits.append(entity)
                    continue
                # Ein Sprachmodell darf einen sicheren Treffer nur um angrenzende Namensteile erweitern.
                for hit in overlapping:
                    if (family(hit.category) == family(entity.category) and hit.category in NAMED
                            and (entity.start < hit.start or entity.end > hit.end)
                            and "\n" not in text[min(hit.start, entity.start):max(hit.end, entity.end)]
                            and len(tokens(text, min(hit.start, entity.start), max(hit.end, entity.end)))
                            <= len(tokens(text, hit.start, hit.end)) + 2):
                        hits[hits.index(hit)] = Hit(min(hit.start, entity.start), max(hit.end, entity.end),
                                                    hit.category, hit.source)
            results.append([views[index].project(hit) for hit in resolve_overlaps(hits)])
        return results


def model_entity_wanted(text, entity, scope, surnames):
    """Begrenzt Sprachmodell-Vorschläge auf Personendaten und schützenswerte Angaben."""
    value = text[entity.start:entity.end]
    parts = value.split()
    folded = normalize(value)
    if entity.category == "PERSON":
        if len(parts) >= 2:
            return True
        # Ein einzelnes Wort ist nur dann ein Name, wenn es ein Vorname ist oder als Familienname bestätigt ist.
        return is_first_name(value) or folded in surnames
    if scope == EXTENDED:
        return True
    if entity.category == "ORT":
        # Orte ohne Personenbezug sind keine Personendaten; Adressen und Wohnorte erfassen eigene Muster.
        return False
    if entity.category == "ORG":
        if len(parts) < 2 or any(word in folded for word in INSTITUTION_WORDS):
            return False
        return any(part[:1].isupper() and normalize(part) not in STOP_WORDS for part in parts)
    return True


def detection_text(page):
    """Seitentext für die Erkennung: weite Abstände (Tabellenspalten) werden zu Zeilenumbrüchen.

    Die Länge bleibt gleich, damit alle Positionen weiter für die Seite gelten. So verbinden Muster und
    Sprachmodelle keine Namen aus nebeneinanderliegenden Spalten.
    """
    words = sorted((word for word in page.words if word.box and word.end > word.start), key=lambda w: w.start)
    if len(words) < 3:
        return page.text
    widths = [(word.box.right - word.box.left) / (word.end - word.start) for word in words]
    char = median(widths) or 0.01
    chars = None
    line = []

    def flush():
        nonlocal chars
        gaps = [(right.box.left - left.box.right, left, right) for left, right in zip(line, line[1:])
                if page.text[left.end:right.start].isspace() and "\n" not in page.text[left.end:right.start]
                and min(left.box.bottom, right.box.bottom) - max(left.box.top, right.box.top)
                > 0.4 * min(left.box.bottom - left.box.top, right.box.bottom - right.box.top)]
        if not gaps:
            return
        typical = median(gap for gap, _, _ in gaps)
        for gap, left, _ in gaps:
            wide = gap > max(2.4 * char, 0.012) and (gap > 2.5 * typical or len(gaps) < 3 and gap > 4 * char)
            if wide:
                chars = chars or list(page.text)
                chars[left.end] = "\n"

    for word in words:
        if line and "\n" in page.text[line[-1].end:word.start]:
            flush()
            line = []
        line.append(word)
    flush()
    return "".join(chars) if chars else page.text


def term_hits(text, value, category="BEGRIFF", source="Eigener Begriff", case_sensitive=False):
    value = AnalysisText(value).text
    if not value.strip():
        return []
    flags = 0 if case_sensitive else re.IGNORECASE
    view = AnalysisText(text)
    return [view.project(Hit(*match.span(), category, source))
            for match in re.finditer(word_pattern(value), view.text, flags)]


# ---------------------------------------------------------------------------
# Wiederholungen im Fall
# ---------------------------------------------------------------------------

def token_pattern(values):
    root = {}
    for value in values:
        branch = root
        for match in TOKEN.finditer(value):
            branch = branch.setdefault(normalize(match.group()), {})
        if branch is not root:
            branch.setdefault(None, set()).add(value)
    return root


def exact_matches(text, pattern):
    if not pattern:
        return
    words = [(part, match.start(), match.end()) for match in TOKEN.finditer(text)
             if (part := normalize(match.group()))]
    for index, (token, start, end) in enumerate(words):
        branch = pattern.get(token)
        pointer = index
        while branch is not None:
            if None in branch and (value := normalize(text[start:end])) in branch[None]:
                yield start, end, value
            pointer += 1
            if pointer >= len(words):
                break
            token, _, end = words[pointer]
            branch = branch.get(token)


ARTICLES = frozenset("der die das den dem des ein eine einer eines einem einen kein keine jede jeder jeden "
                     "dieser diese dieses diesem diesen the a an this that these those".split())


def after_article(text, start):
    match = re.search(r"(\w+)[ \t]+$", text[max(0, start - 14):start])
    return bool(match) and match.group(1).casefold() in ARTICLES


def surname_of(value):
    """Familienname einer vollständigen Personenangabe oder ``None``."""
    if "," in value:
        head = value.split(",", 1)[0].split()
        return head[-1] if head else None
    parts = [part for part in value.split() if len(part.rstrip(".")) > 1]
    return parts[-1] if len(parts) >= 2 else None


def find_repetitions(documents, draft=None, decisions=None, changed=None, excluded=()):
    """Überträgt Namen und Organisationen auf alle Fundstellen im Fall und markiert echte Zuordnungskonflikte.

    Vollständige Namen werden überall gesucht, Familiennamen bekannter Personen zusätzlich als Kurzform
    («Herr Weber», «Weber sagte»), jedoch nicht nach einem Artikel («der Weber») und nicht als Teil eines
    Doppelnamens. Eine Fundstelle innerhalb eines längeren bekannten Namens wird nicht doppelt geführt.
    """
    decisions = decisions or {}
    excluded = set(excluded)
    observed = defaultdict(Counter)
    evidence = defaultdict(Counter)
    strong = defaultdict(set)
    capitalized = defaultdict(bool)
    registry = defaultdict(dict)
    surnames = set()
    if draft:
        for key in draft.confirmed:
            code = draft.assignments.get(key)
            category, _, phrase = key.partition("/")
            if code and phrase:
                registry[phrase.partition("\x1f")[0]][(category, phrase)] = code
    pages = [(doc, page) for doc in documents for page in doc.pages]
    for _, page in pages:
        for hit in page.hits:
            if hit.scope:
                continue
            category, phrase = hit.key(page.text)
            if not phrase:
                continue
            observed[phrase][category] += strength(hit)
            if page.text[hit.start:hit.start + 1].isupper():
                capitalized[phrase] = True
            if hit.source in STRONG:
                strong[phrase].add(family(category))
                evidence[phrase][category] += strength(hit)
            if family(category) == "PERSON" and hit.source not in ("Textauswahl", "Treffergrenze"):
                last = surname_of(hit.value(page.text))
                folded = normalize(last.strip(".,;:")) if last else ""
                if (len(folded) >= 3 and folded not in STOP_WORDS and folded not in excluded
                        and not is_first_name(folded) and not folded.endswith(NOUN_ENDINGS)):
                    surnames.add(folded)
    for last in surnames:
        observed[last]["PERSON"] += 1
        capitalized[last] = True
    propagation = {
        phrase for phrase, types in observed.items()
        if len(phrase) >= 4 and phrase not in excluded and phrase not in STOP_WORDS
        and any(family(kind) in {"PERSON", "ORG", "ORT"} for kind in types)
    } | {last for last in surnames if len(last) >= 3}
    pattern = token_pattern(propagation | registry.keys())
    for doc, page in pages:
        if changed is not None and id(page) not in changed:
            continue
        by_span = defaultdict(list)
        kept = []
        for hit in page.hits:
            if not hit.conflict and (hit.scope or hit.key(page.text) in decisions
                                     or hit.source in ("Textauswahl", "Glossar", "Treffergrenze")):
                kept.append(hit)
            elif hit.source not in {"Wiederholung im Fall", "Fallzuordnung"}:
                by_span[hit.start, hit.end].append(hit)
        view = AnalysisText(page.text)
        matches = {}
        for start, end, phrase in exact_matches(view.text, pattern):
            if capitalized[phrase] and phrase not in registry and not view.text[start].isupper():
                continue
            if phrase in surnames and phrase not in observed_direct(observed, phrase, surnames) and (
                    after_article(view.text, start) or view.text[start - 1:start] == "-"
                    or view.text[end:end + 1] == "-"):
                continue
            occurrence = view.project(Hit(start, end, "", ""))
            span = occurrence.start, occurrence.end
            matches[span] = (phrase, occurrence.canonical)
            by_span.setdefault(span, [])
        # Eine Fundstelle innerhalb eines längeren Namens («Weber» in «Anna Weber») wird nicht doppelt geführt.
        spans = sorted(by_span, key=lambda span: (span[0], -span[1]))
        contained = set()
        active = []
        for inner in spans:
            active = [(span, score) for span, score in active if span[1] > inner[0]]
            inner_best = max((strength(hit) for hit in by_span[inner]), default=0)
            if any(inner[1] <= outer[1] and inner_best <= score for outer, score in active):
                contained.add(inner)
            active.append((inner, max(inner_best, 3 if inner in matches else 0)))
        for (start, end), hits in sorted(by_span.items(), key=lambda entry: (entry[0][0], -entry[0][1])):
            if (start, end) in contained:
                continue
            local = max(hits, key=lambda hit: (strength(hit), hit.category), default=None)
            phrase, canonical = matches.get((start, end), ("", ""))
            if local:
                phrase, canonical = normalize(local.value(page.text)), local.canonical
            known = registry.get(phrase, {})
            codes = set(known.values())
            scopes = any("\x1f" in group[1] for group in known)
            global_keys = sorted(group for group in known if "\x1f" not in group[1])
            scores = observed.get(phrase, {})
            proof = evidence.get(phrase, {})
            # Sichere Belege (Anrede, Namensmuster, Muster) entscheiden vor der Häufigkeit der Modellvorschläge.
            winner = max(scores, key=lambda k: (proof.get(k, 0), scores[k], k in FAMILIES, k), default="BEGRIFF")
            category = global_keys[0][0] if len(codes) == 1 and global_keys else winner
            reason = ""
            if len(codes) > 1 or scopes and not global_keys:
                reason = "Gleiche Schreibweise ist bei mehreren oder einzeln zugeordneten Entitäten hinterlegt."
            elif len(strong[phrase]) > 1:
                reason = "Unterschiedliche Bedeutungen im Fallkontext."
            elif (local and local.source in STRONG and known
                  and family(category) != family(local.category)):
                reason = "Die Bedeutung dieser Stelle widerspricht der gespeicherten Zuordnung."
            overlap = any(hit.start < end and hit.end > start and (hit.start, hit.end) != (start, end)
                          for hit in kept)
            if overlap and (not local or local.source not in STRONG):
                continue
            if any((hit.start, hit.end) == (start, end) for hit in kept):
                continue
            scope = (f"{doc.source_digest or doc.digest}:{page.index}:{start}:{end}"
                     if reason and (known or len(strong[phrase]) > 1) else "")
            hit = Hit(start, end, category, "Fallzuordnung" if known and not reason else
                      local.source if local else "Wiederholung im Fall", scope, reason, canonical)
            kept.append(hit)
        page.hits = sorted(kept, key=lambda h: (h.start, h.end, h.category))


def observed_direct(observed, phrase, surnames):
    """Kurzformen, die bereits selbst als Name erkannt wurden, gelten ohne Zusatzprüfung."""
    counts = observed.get(phrase, {})
    return {phrase} if sum(counts.values()) > 1 or phrase not in surnames else set()
