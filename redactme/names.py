"""Verbreitete Vornamen für die Personenerkennung.

Das Verzeichnis dient drei Zwecken: Es erkennt «Vorname Nachname» auch dort, wo das Sprachmodell nichts findet,
es trennt nebeneinanderstehende Namen (etwa in Tabellen) und es bestätigt einzelne Namensteile. Enthalten sind
häufige Vornamen aus dem deutsch-, französisch-, italienisch- und englischsprachigen Raum sowie verbreitete
Namen aus Südosteuropa, der Türkei, dem arabischen Raum, Portugal und Spanien. Namen, die zugleich häufige Wörter
sind (etwa «Will» oder «Mark»), fehlen bewusst.
"""
from .model import normalize


_NAMES = """
aaron abdul abdullah adam adem adnan adrian adriana adrienne agnes ahmad ahmed aisha alain alan albert alberto
albin aldo aleksandar aleksandra alessandra alessandro alessia alex alexa alexander alexandra alexandre alexis
alfred alfredo ali alice alicia alina aline alisha alma amadeo amalia amanda amar amelie amina amir amira ana
anastasia andrea andreas andrei andrej andrew andrin anela angela angelika angelo anita anja anke ann anna
annabelle annalena anne annette annika anouk anselm anthony anton antonella antonia antonio arben arda arian
ariane arif arjeta armin arnaud arne arno arthur artur aurelia aurelie aurora ayla aylin ayse barbara bastian
beat beata beatrice beatrix ben benedikt benjamin bernadette bernard bernd bernhard bertrand besart besnik
bettina bianca birgit bjoern björn blerim blerta bogdan boris brigitte bruno burak burim caroline carina carla
carlo carlos carmen carola carolina caroline cäcilia cecile cecilia cedric celine charlotte chiara chloe
christa christel christian christiane christina christine christoph christophe cindy claire clara claude
claudia claudio clemens colin conrad constantin cora cornelia corinne cristina cyril cyrill damian daniel
daniela daniele danijel dario darko david davide deborah denis denise dennis diana diego dieter dimitri
dimitrios dirk dominic dominik dominique doris dragan dušan dusan edith eduard edwin egon elena eleonora
elias elif elisa elisabeth elise ella ellen elmar elsa elvira emil emilia emilie emily emine emma emre enrico
enzo eric erich erik erika erion ernst ervin esra esther ethan eugen eva evelyn evelyne fabian fabienne fabio
fabrice fatima fatma felix ferdinand fernando filip filipa filippo finn fiona florian florence florentina
francesca francesco franco françois francois franz franziska frederic frédéric frederik frida friedrich
fritz gabriel gabriela gabriele gabrielle gaby gaetano georg george georges gerald gerhard gerda gertrud
gianluca gianni gilbert gilles gina giorgio giovanna giovanni gisela giulia giuseppe gottfried gregor
gregory greta gudrun guido guillaume günter gunter günther gustav hakan halil hanna hannah hannes hans
hanspeter hans-peter hans-rudolf harald hasan hassan hatice hedwig heidi heike heinrich heinz helen helena
helene helga helmut henri henrik henry herbert hermann hilde hildegard hugo hüseyin hussein ibrahim ida
igor ilona ilse imke ines ingrid irene irina iris isabel isabella isabelle ismail ivan ivana ivo jacqueline
jacques jakob jan jana janina janine jasmin jasmina jason jean jean-claude jean-luc jean-marc jean-pierre
jelena jennifer jens jeremy jérôme jerome jessica joachim joana jochen joel johann johanna johannes john
jonas jonathan jordan jörg jorg josé jose josef joseph josephine josip judith julia julian juliane julien
julius jürg jürgen jurgen justin kai karim karin karl karolina katarina katharina kathrin katja katrin kemal
kenan kerstin kevin kilian kim klara klaus konrad konstantin kristina kurt lara larissa lars laura laurent
laurence laurin lea leandro lena leo leon leonardo leonie lia liam lily lina linda lisa livia lorenz lorenzo
louis louise luana luc luca lucas lucia lucie ludwig luis luisa lukas luka luzia lydia magdalena mahmoud
maja malik manuel manuela marc marcel marcello marco margareta margrit maria mariana marianne marie marina
mario marion marius marko markus marlene marta martha martin martina mateo mathias mathieu matteo matthew
matthias mattia maurice mauro max maxim maxime maximilian mehmet melanie melina melissa merve mia micha
michael michaela michel michele michelle miguel mila milan milena mira mirco mirjam miriam mohamed mohammad
mohammed monika monique moritz muhammed murat mustafa nadia nadine nadja natalia natalie nathalie nathan
nicola nicolas nicole niklas niko nikola nikolai nikolaus nils nina noah noel noemi nora norbert oliver
olivia omar oscar oskar otto pamela paolo pascal pascale patricia patrick paul paula pauline pedro peter
petra philipp philippe pia pierre pietro priska rachel rafael raffaele rahel raimund rainer ralf ralph ramona
raphael raquel rebecca regina regula reinhard remo renata renate rene rené ricardo riccardo richard rita
robert roberta roberto robin roger roland rolf roman romy ronald rosa rosemarie ruben rudolf ruedi ruth sabine
sabrina sacha sahin samantha samira samuel sandra sandro sara sarah sascha selin selina serena sergio severin
silvan silvana silvia silvio simon simona simone sina sofia sonja sophia sophie stefan stefania stefanie
steffen stephan stephanie sven svenja sylvia sylvie tamara tanja tatjana teresa theo theodor theresa thierry
thomas thorsten tiago tim timo timon tobias tom tomas tomasz toni tony tristan ueli ulrich ulrike urs ursula
uwe valentin valentina valeria valerie vanessa vera verena veronica veronika victor vincent viktor viktoria
vincenzo viola virginie vladimir walter werner wilhelm william willi wolfgang xavier yannick yasemin yusuf
yves zeynep zoe zoran
"""

FIRST_NAMES = frozenset(normalize(name) for name in _NAMES.split())


def is_first_name(token):
    value = normalize(token.strip(".,;:()"))
    return value in FIRST_NAMES or "-" in value and all(part in FIRST_NAMES for part in value.split("-") if part)
