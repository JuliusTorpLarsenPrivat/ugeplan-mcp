# Ændringer

## 0.47.0 (2/1-2027)

Julius 2/1: "hvorfor virker lytteren ikke". Claude-loginet på Mac'en var udløbet, så Majas "Lav ny madplan" fejlede, og loggen sagde kun "kode 1, success".

- **Langtidsnøgle:** `ugeplan-mcp claude-noegle` gemmer en nøgle fra `claude setup-token` i nøgleringen. `claude -p` bruger den i stedet for det almindelige login. Nøglen vises og logges aldrig.
- **Advarsel på Telegram:** lytteren prøver loginet en gang om dagen (og straks efter en loginfejl) og skriver til den første tilkoblede telefon, hvis det ikke virker, eller hvis det udløber inden for 7 dage (nøglen: 14 dage). Intet net eller en forbrugsgrænse giver ingen advarsel.
- **Loggen** viser tjenestens egen fejlbesked, fx at loginet er udløbet. Aldrig beskeden eller svaret.
- `tjek.zsh` prøver også loginet.
- Intet nyt MCP-værktøj, så Claude-appen skal ikke genstartes. Lytteren genindlæser selv koden.

## 0.45.1 (6/12-2026)

Julius 6/12: "det hele skal ske med det samme". En undtagelse fra Telegram (`klar 7`, `klar 15/1 7:00 80%`, "ingen afgang", `klar normal`) slog først igennem i Home Assistant ved næste hele time.

- Efter hver ændring i `calendar.bil_afgang` (opret, erstat, slet) sender lytteren hændelsen `bil_undtagelse_gemt` til Home Assistant. Automatiseringen "Bil: sæt sluttid for opladning" lytter på den og opdaterer sluttid, mål i nat og listen over undtagelser med det samme (testet live: under 1,5 s).
- Vagten tillader kun netop `/api/events/bil_undtagelse_gemt`, ingen andre hændelser.
- Fejler beskeden, står undtagelsen der stadig; automatiseringen tager den så ved sin næste kørsel (nu hvert 5. minut).
- Intet nyt MCP-værktøj, så Claude-appen skal ikke genstartes. Lytteren genindlæser selv koden.

## 0.45.0 (3/12-2026)

Julius 3/12: "Oplad gæstebil" (Smarthome PRD del 6). Home Assistant har fået kontakten `input_boolean.gaesteladning`, der sætter EV Smart Charging på pause, starter laderen straks, tæller gæstens kWh og kr. for sig og slår sig selv fra, når kablet tages ud.

- **Faste beskeder uden AI:** *"oplad gæst"*, *"lad gæstebil"*, *"gæsteladning"*, *"start gæsteladning"* slår kontakten til; *"stop gæst"*, *"stop gæsteladning"*, *"gæsteladning fra"* slår den fra. Svaret siger, hvad der sker, og ved stop gæstens kWh og kr. indtil nu (det sidste kvarter kommer med i beskeden i HA-appen). Står den allerede til, startes den ikke igen.
- *"bil"* og `bil_status` siger "Gæsteladning er i gang", når kontakten står til.
- Kun `input_boolean.gaesteladning` er tilføjet til det, der må skrives (til/fra); `input_number.gaest_kwh` og `gaest_kr` læses kun.
- Intet nyt MCP-værktøj, så Claude-appen skal **ikke** genstartes. `claude -p` henviser til de faste beskeder. "Gæst" tæller som bil-snak, så tvetydige beskeder om gæsten går til `claude -p`, ikke beholdningen.
- Virker uden ændring mod en Home Assistant uden gæsteladning (status som før).

## 0.44.1 (3/12-2026)

- **Ingen afgang:** *"jeg skal ikke bruge bilen lørdag"*, *"bilen holder fri i morgen"* og *"ingen afgang 24/12"* lægger en heldagsbegivenhed "Ingen afgang" i `calendar.bil_afgang`. Home Assistant lader så dagen igennem i de billigste timer og forvarmer ikke. Der er kun én undtagelse pr. dag, så en klar-tid samme dag slettes først, som ved "klar". En ugedag er den næste morgen med den ugedag, der ikke er gået endnu.
- Fortrydes med *"klar normal"* eller en ny tid, som i dag. *"lad til 90 i nat"* overskriver den ikke.
- *"bil"* og `bil_status` siger "Ingen afgang lørdag – lader i dagens billigste timer", når `input_boolean.bil_ingen_afgang` er on, eller når "Ingen afgang" står i kalenderen næste morgen. `input_boolean.bil_ingen_afgang` kan kun læses herfra.
- "Ingen afgang" læses aldrig som en tid, hverken i kalenderen eller i listen ("søn 20/12 ingen afgang").
- `bil_planlaeg` tager `tid="ingen afgang"`, så `claude -p` og AI-assistenten også kan det. Værktøjets beskrivelse er ændret, så AI-appen skal genstartes for at se det.
## 0.44.0 (2/12-2026)

Julius 28/11: *"udbyg og gør det til at den fatter menneskesprog og ikke kun kommandoer"*, og begge telefoner må styre.

- **Varmepumpen fra Telegram i almindelig tale** (Panasonic i stuen, nyt modul `varme.py`). Uden AI: *"hvor varmt er der?"*, *"er varmen tændt?"*, *"hvad har varmen kostet i dag?"* (status: inde, ude, mål, drift, effekt, kWh og kr. i dag og i går), *"tænd varmen"*, *"sluk varmen"*, *"sæt varmen til 22"*, *"skru op for varmen"*, *"lidt koldere"*, *"vi lufter ud"* (kun blæs, høj), *"færdig med at lufte ud"*, *"sov godt"* / *"vi går i seng"* (slukker i 45 min og tænder igen som før), *"tænd varmen igen"*, *"varmepumpen larmer"* (stille), *"blæser på høj"*.
- Alt andet om varmen, og alt med tid, betingelse eller nægtelse (*"sluk varmen kl. 22"*, *"det er koldt herinde"*), går til `claude -p` med de nye værktøjer `varme_status`, `varme_styr` og `varme_sov_godt`. Aldrig til beholdningen.
- Kun `climate.stue_stue` (varme, luft ud, sluk, temperatur 16–30 °C, blæser, styrke), `script.varme_sov_godt` og `timer.varme_sov_godt` kan ændres herfra. Køl, affugt og auto kan ikke vælges. Vagten tillader kun de seks nye services.
- Spørgsmål om varmepumpen besvares uden AI, også mens en madplan kører. Nævner beskeden et andet apparat (*"er lyset tændt i stuen?"*), går den til `claude -p` som før.
- Kræver én genstart af Claude-appen (nye værktøjer).

## 0.43.0 (2/12-2026)

Julius 2/12: "kan man også altid ændre beholdning eller profilindstillinger fra Telegram?" Nej, der var to huller. Begge er lukket.

- **Beholdningen virker altid:** *"har 2 kg kartofler"*, *"mælk er brugt"*, *"fortryd"* osv. retter nu beholdningen med det samme, også mens en madplan kører, en plan venter på "bestil", eller søndagsspørgsmålet venter. Mens en plan er i gang, gemmes beskeden desuden ulæst til AI-assistenten/madplanen som et svar. Beholdningen retter varer med samme navn, så det gør intet, at AI'en gemmer det samme bagefter. Tager ingen AI svaret lige nu, siges det som før.
- **Profil og beholdning via `claude -p`:** `claude -p` må nu bruge `opdater_profil` og `opdater_beholdning` (kun lokale filer, aldrig butikkerne). Så virker *"sæt ugebudgettet til 1500"*, *"vi er 3 personer fremover"* og *"vi løb tør for mel"* fra Telegram. Claude læser profilen/beholdningen først, bruger aldrig `erstat_alt` og siger bagefter, hvad der er ændret. Kurven og madplanen kan stadig ikke ændres herfra, og der bestilles og betales aldrig.
- Et ønske, der huskes i profilen (*"husk …"*, *"fremover …"*), gemmes stadig ordret uden AI, men går nu også til `claude -p`, så en indstilling kan rettes med det samme. Mens en madplan kører, går det til madplanen som før.

## 0.42.3 (2/12-2026)

- **Om hjemmet besvares altid** (Julius 2/12): nævner en besked lys, varme, strøm, døre, apparater eller bilen, mens en madplan kører, svarer `claude -p` på den med det samme. Er det alligevel et svar til madplanen (fx "tænd for ovnen til lasagnen"), svarer `claude -p` kun `TIL_MADPLAN`, og beskeden går til madplanen som før. Fejler `claude -p`, eller er grænsen nået, tager madplanen den også. Ordlisten er `ha_besked.HJEM_ORD`.

## 0.42.2 (2/12-2026)

Fundet 1/12: Maja skrev *"Lav madplan"* på Telegram, og intet skete. Søndagsspørgsmålet ("Hej! Ny madplan på vej.") var sendt 29/11, men AI-assistenten i appen gik i stå, så i tre døgn blev alle beskeder gemt til en AI-assistent, der ikke kørte ("Modtaget. AI-assistenten er ikke i gang …").

- Er søndagsspørgsmålet det eneste, der venter, og kører hverken AI-assistenten eller madplanen i baggrunden, tager `claude -p` nu beskeden. Er den et svar på spørgsmålet (køleskab, rester, antal aftener) eller *"lav madplan"*, starter madplanen i baggrunden med beskeden. Andet besvares som normalt.
- Kører AI-assistenten eller madplanen, eller venter en plan på "bestil", går svarene til den som før. Beholdningen røres stadig ikke af svar på spørgsmålet.

## 0.42.1 (28/11-2026)

- **Batteri-% fra estimatet:** *"bil"*, `bil_status` og svar fra `claude -p` bruger nu `sensor.bil_batteri_estimat` (BMW's seneste % plus laderens kWh siden), som følger med under opladning. BMW's eget tal opdateres ikke under opladning, så 28/11 blev bilen ladet til 95 % i stedet for 80 %. Er estimatet unavailable, bruges BMW's tal med "(BMW, kan være gammelt)".
- Estimatet kan kun læses herfra. Ingen nye værktøjer.

## 0.42.0 (28/11-2026)

Fundet i brug 28/11 kl. 15.20: Maja skrev *"Hejsa, kan vi gøre klar til at bestille varer igen?"* og fik at vide, at hun skulle bede AI-assistenten i appen.

- **Madplan fra Telegram i almindelig tale:** vil I i gang med en madplan (*"kan vi gøre klar til at bestille varer igen?"*, *"lav en madplan"*, *"vi skal handle ind til næste uge"*), forstår `claude -p` det og starter hele forløbet i baggrunden. Begge telefoner får besked, og så kommer det første spørgsmål om køleskabet, præcis som når I beder om det i appen.
- Madplanen kører i sit eget `claude -p` med hele ugeplan-serveren (den kan stadig hverken bestille eller betale), Garmin og Home Assistant kun læsning. Kun én ad gangen, højst 6 timer. Svarer ingen i 3 timer, siger den til og stopper.
- Mens den kører, går jeres svar til madplanen ("Modtaget."), ikke til `claude -p` eller beholdningen.
- Kan den ikke starte, står der det, og at I kan bede AI-assistenten i appen. Fejl fra `claude` skrives i `claude-p/madplan.log` i datamappen.
- Ingen genstart af appen (ingen nye værktøjer).

## 0.41.1 (27/11-2026)

Fundet i den rigtige test 27/11 kl. 21.10: *"Hvad kostede det at lade i nat"* fik hele forbrugstabellen.

- **Svar på den periode, der spørges om:** nævner beskeden en periode, svarer botten kun om den, i én kort sætning, fx "I nat er der ladet 12,0 kWh for 24,60 kr. (2,05 kr./kWh), 0,60 kg CO2." Uden periode (*"forbrug"*, *"hvad har opladningen kostet?"*) kommer tabellen som før.
- Perioder: *i nat*/*i morges* (kl. 6–18: seneste 24 t, eller i dag, hvis den er 0), *i dag*, *i går*, *denne måned*/*i november*, *sidste måned*/*i oktober*, *i år*, *i alt*, *sidste opladning*, *seneste 24 timer*/*7 dage* og *nu* (strømprisen).
- Kan den ikke slås sikkert op (*"i nat"* om aftenen, *"denne uge"*, *"sidste uge"*, en dato, *"i morgen"*), går beskeden til `claude -p` med samtalen. Perioder før 26/11-2026 får et ærligt "har kun tal fra 26/11-2026".
- Nye sensorer (kun læsning): `sensor.bil_{kwh,kr,co2}_i_dag`. *I går* og *sidste måned* kommer fra `last_period`, men kun når måleren beviseligt blev nulstillet ved periodens start.
- `bil_forbrug` giver også `i_gaar` og `sidste_maaned`, og `claude -p` bedes svare kort om netop den spurgte periode. Ingen nye værktøjer.

## 0.41.0 (27/11-2026)

- **Opladningsforbrug på Telegram:** spørg bare, fx *"hvor meget har vi ladet for i november?"*, *"hvor meget CO2 i år?"* eller *"er det billigt at lade nu?"*. Botten svarer med kWh, kr., kg CO2 og kr./kWh for sidste opladning, seneste 24 t og 7 dage, denne måned, i år og i alt (talt fra 26/11-2026), plus strømprisen og CO2 nu og den billigste kommende time.
- Ingen kommandoer at huske: beskeder om forbrug, CO2, kWh eller pris + opladning besvares med det samme uden AI. Spørges der om en anden periode ("i oktober", "i går", "sidste måned") eller er det uklart, svarer `claude -p` med det nye værktøj `bil_forbrug` (kun læsning) og samtalen.
- Kun læsning: de nye sensorer kan kun læses herfra.
- **"Sat til laderen" er robust:** *"bil"* bruger nu den fælles `binary_sensor.bil_sat_til_laderen` (laderens live-status først, BMW's stik kun som frisk reserve) i stedet for EV Smart Chargings switch, der er en indstilling og kunne sige "ikke sat til", selv om bilen sad i. Ved ikke Home Assistant det, står der "Ved ikke, om bilen er sat til (laderen svarer ikke)", aldrig "ikke sat til". Sidder den i, står det også.
- Kræver én genstart af Claude-appen (ét nyt værktøj).

## 0.40.1 (27/11-2026)

Fundet i den første rigtige test af bilen på Telegram.

- *"Slet undtagelsen igen"*, *"slet undtagelsen i morgen"* og *"fjern undtagelsen"* fjerner nu næste morgens undtagelse (som *"klar normal"*). Før tog beholdningen dem ("Fandt ikke: undtagelsen igen.").
- **Botten forstår sammenhængen:** nævner en besked bilen (undtagelse, opladning, afgang, kalender …) uden at være en sikker fast kommando, eller er den kort og tvetydig (*"slet den igen"*, *"nej, kl. 9 i stedet"*) lige efter en snak om bilen, går den aldrig til beholdningen, men til `claude -p` med de seneste 10 beskeder. Samme værktøjer som før: kun bil_* og de læsende Home Assistant-værktøjer.
- Svar fra `claude -p` startede med "Svar til Julius: Svar til Julius:". Nu står det højst én gang i loggen og aldrig i selve svaret.
- Ingen nye værktøjer: ingen genstart af Claude-appen nødvendig.

## 0.40.0 (27/11-2026)

- **Bilen fra Telegram:** har I Home Assistant med EV Smart Charging, kan en koblet telefon skrive *"bil"* (klar-tid, planlagt opladning, batteri, elpris), *"klar 7"* eller *"klar 07:30"* (bilen skal være klar næste morgen, kun denne gang), *"klar normal"* (tilbage til fast tid), *"oplad nu"* og *"stop opladning"*. Botten klarer det selv, uden AI, og svarer med det samme.
- `claude -p` kan nu også svare på spørgsmål om huset ud fra Home Assistant (kun læsning) og styre bilen med de samme handlinger (nye værktøjer `bil_status`, `bil_klar`, `bil_oplad` m.fl.). Intet andet i Home Assistant kan ændres.
- Sæt op med `ugeplan-mcp ha-opsaet`: læser et langtidstoken fra udklipsholderen, gemmer det i nøgleringen og tjekker det. Se [docs/MAC.md](docs/MAC.md) trin 9.
- Vagten tillader kun jeres egen Home Assistant på hjemmenettet, kun den adresse, der er sat op, og kun læsning af tilstande og tryk på knapper. Et tryk på "oplad nu" sendes aldrig to gange.
- **Ladeniveau, planlagte undtagelser og forvarmning:** *"klar 7 100%"* (klar-tid med ladeniveau), *"lad til 90"* (hver nat) og *"lad til 100 i nat"*, *"klar 5/12 5:30 100%"* (planlagt undtagelse en bestemt dag), *"undtagelser"* (de næste), *"forvarm nu"*, *"forvarmning til/fra"* og *"forvarm under 5"*. *"bil"* viser nu også mål i nat, forvarmning, udetemperatur og planlagte undtagelser. Nye værktøjer til `claude -p`: `bil_lad_til`, `bil_planlaeg`, `bil_forvarm`, `bil_forvarmning`.
- Alle undtagelser ligger nu i kalenderen "Bil afgang" (ses under "Planlagte undtagelser" på dashboardet), også *"klar 7"* til næste morgen (i morgen fra kl. 6, ellers i dag). Én pr. dag: en ny erstatter den gamle, og *"klar normal"* sletter den. "Undtagelse i nat" (`input_boolean.undtagelse_i_nat`) bruges ikke længere.
- Vagten tillader kun `input_number/set_value`, `calendar/create_event`, `input_boolean/turn_on|turn_off` (kun forvarmning), læsning af kalendere og websocket til netop `calendar/event/delete` i bilens kalender. `ha.SKRIV` og `ha.WS_SKRIV` bestemmer præcis hvilke enheder. Ny afhængighed: `websockets` (sletning kan kun ske via websocket).
- Kræver én genstart af Claude-appen (syv nye værktøjer).

## 0.39.0 (25/11-2026)

- **Svar på fri tekst med det samme:** skriver en koblet telefon noget, som botten ikke selv klarer, mens ingen AI-assistent eller madplan er i gang (fx "hvad skal vi have i aften?" eller "hvordan sov jeg?"), spørger lytteren headless Claude Code (`claude -p`) med ugeplan- og Garmin-serverne og sender svaret tilbage på Telegram. Kræver, at `claude` er installeret og logget ind på maskinen (se [docs/MAC.md](docs/MAC.md)). Uden `claude` er alt som før.
- Faste kommandoer (OK UGE-xxxx, ja til bytteforslag, menu, beholdning) klares stadig uden AI.
- `claude -p` får kun værktøjer, der læser: ingen ændringer i kurv, plan, profil eller beholdning, ingen indbyggede værktøjer (Bash, filer, web), og der bestilles og betales aldrig.
- Højst 20 kørsler i timen for hele husstanden. Derefter en kort besked, og beskeden gemmes til AI-assistenten.
- Kører på Claude-abonnementet: en `ANTHROPIC_API_KEY` i miljøet fjernes før kaldet.
- Svaret går kun til den, der spurgte, fordi det kan indeholde helbredsdata.
- Slås fra med `{"fra": true}` i `claude_p.json` i datamappen.

## 0.38.2 (24/11-2026)

- Rettet: `ugeplan-mcp telegram-opsaet udklipsholder` virker nu på Mac (pbpaste). Før kaldte den PowerShell og stoppede med en fejl.
- Rettet: `mac/tjek.zsh` sagde "Claude kører ikke", selvom appen kørte. Tjekket bruger nu `ps` i stedet for `pgrep`.

## 0.38.1 (17/11-2026)

- Rettet: på Windows åbnede Telegram-lytteren et Terminal-vindue, hver gang AI-appen startede. Den starter nu med en skjult konsol.

## 0.38.0 (13/11-2026)

- **Tilbud først:** når madplanen starter, henter koden ugens tilbud i butikkerne, sorterer dem efter det, I faktisk køber (fisk, fugl, kød og de faste varer) og efter profilen (frost, øko, færdigretter, smagsvarianter, fedtprocent, mindst 85 % osv.), og foreslår ugens butik. Menuen bygges på tilbuddene i den butik, så en ret aldrig er bygget på et tilbud, I ikke får.
- Har I kød i fryseren (eget vildt, en kvart ko), tæller kødtilbud ikke med i valget af butik.
- Fugl på lager: et stort tilbud på fugl giver et spørgsmål om at købe ekstra til fryseren.
- Ugens tilbud på fisk, fugl og kød gemmes i `tilbud_historik.json`, så det kan ses, hvor tit der er gode tilbud.

## 0.37.0 (10/11-2026)

- **Garmin er nu en del af ugeplan-mcp.** Den valgfri Garmin-del installeres med `ugeplan-mcp[garmin]` og giver serveren `garmin-mcp` (søvn, hvilepuls, skridt, kalorier, træninger, vægt og dagens belastning, kun læsning). Se [docs/GARMIN.md](docs/GARMIN.md).
- Telegram-lytteren henter dagens niveau direkte fra Garmin-delen, når den er installeret. `garmin-opsaet` behøves ikke længere, men virker stadig.
- `ugeplan-mcp opsaet` spørger, om I vil bruge Garmin, og skriver begge servere ind i jeres AI-app.

## 0.36.0 (10/11-2026)

- **Ugens budget gælder en normal uge** (beskrevet i profilens note). Færre dage hjemme, gæster og andre ændringer tilpasser budgettet, og AI'en skriver, hvordan den regnede.
- **Eget vildt og kød fra fryseren trækkes fra budgettet**, så det kan ses i ugens pris.
- Frost-reglen gælder nu også kød ("kød fra frost"). Husstandens eget vildt fra fryseren må gerne bruges.
- Ny guide: [docs/PROFIL.md](docs/PROFIL.md) forklarer profilens felter, giver gode råd og viser et eksempel.

## 0.35.0 (10/11-2026)

- **Større pakker, færre penge:** `sammenlign_liste` siger i linjens `tip`, når dobbelt mængde af samme vare (større pakke eller mængdetilbud) er mindst 15 % billigere, eller når den valgte pakke allerede dækker to retter.
- Forløbet planlægger efter det: én hovedingrediens til to retter med forskelligt tilbehør, eller samme tilbehør til to forskellige retter. Friskt kød ligger tæt eller fryses halvt, og fersk fisk deles aldrig.

## 0.34.1 (10/11-2026)

- Rettet: `garmin-opsaet` gemmer den fulde sti til uv, så lytteren også finder den på macOS, hvor apps kun får en kort PATH.
- Lytteren logger, når Garmin-niveauet ikke kan hentes (fejltype og personens navn, aldrig tal fra uret).

## 0.34.0 (10/11-2026)

- **Agil plan efter træning** (kræver Garmin-data og en maskine, der er tændt):
  - Når planen laves, lægges energirige retter på de dage, I plejer at træne.
  - I løbet af ugen foreslår botten uden AI at bytte retter, når en dag bliver hårdere eller roligere end planlagt.
  - "ja" bytter retterne og den fastgjorte menu.
  - Fersk fisk flyttes aldrig, og noget, der skal tøs op, flyttes aldrig til i dag. Der kommer højst ét forslag om dagen og en påmindelse kl. 20 om optøning.
- Profilen har fået felterne `garmin` (hvem der har sagt ja) og `aftensmad` (standard 18.30).
- Madplanen gemmer `retinfo` pr. ret: hvilken slags dag retten passer til, om den er fast, og om den skal tøs op.
- Ny kommando: `ugeplan-mcp garmin-opsaet MAPPE [VENV]`.
- Forslag og påmindelser gemmes i `haendelser.json`.
- IDEER.md med idéer til senere.

## 0.33.0 (10/11-2026)

- **Beholdningen fra telefonen:** "skudt et rådyr, ligger i fryseren", "har 2 kg kartofler" og "fortryd" klares af botten selv, med svar med det samme. Mens en madplan er i gang, går beskederne til AI'en som før.
- **Lytteren følger AI-appen:** den starter, når serveren starter, og kører, så længe appen er åben. Den stopper ikke længere efter 24 timer. På en maskine, der altid er tændt, svarer botten altid.
- README: nyt afsnit, *Hvad kræver hvad*, om hvad hvert niveau af udstyr giver.
- Rettet: lytteren kunne ikke starte hos en helt ny bruger, fordi datamappen ikke fandtes endnu.

## 0.32.0 (10/11-2026)

- **Åben for alle AI-apps med MCP.** Guiden spørger, hvilken app du bruger (Claude Desktop, Claude Code, Cursor, VS Code eller en anden), og viser præcis, hvad der skal sættes ind. README'en har en tabel over, hvad der virker.
- Telegram-beskederne siger "AI-assistenten" i stedet for "Claude".

## 0.31.0 (10/11-2026)

- Rettet: skabsvarer i beholdningen (fx kartofler, hvidløg, krydderier) blev regnet med uge efter uge, også når en ret havde brugt dem. Varer noteret før sidste fyldte kurv står nu under "Tjek, at I har", og "har X" gemmes, så de tæller igen.

## 0.30.0 (10/11-2026)

- Rettet: BilkaToGo viste ikke, at en vare var frost. Nu står der "400 g / frost" som hos nemlig, og forløbet forbyder frost, når profilen siger "kun fersk".
- Spørgsmålet om køleskabet beder om ca. mængder, og varer uden mængde kommer på "Tjek, at I har" med den mængde, ugen skal bruge.
- Rettet: når kurven ikke kunne fyldes, så husstanden værktøjets instrukser til Claude på Telegram.
- Rettet: Telegram-lytteren stoppede, når kurven var fyldt, så sene rettelser gik tabt. Den lytter nu videre.
- Rettet: en plan lavet om søndagen med "Søn: …" sidst gav en forkert advarsel om levering, og en aften med rester talte som planens første dag med indkøb.
- Rettet: ændringer i butikkernes kode slog først igennem efter en genstart af Claude Desktop.

## 0.29.0 (9/11-2026)

- **Guide til første opsætning:** `ugeplan-mcp opsaet` tager butikker, Telegram og Claude Desktop ét trin ad gangen. Første "lav madplan" med en tom profil starter en kort samtale om husstanden.
- **Brug kun det, du har:** én butik, ingen butik (nemligs priser og opskrifter som gæst), med eller uden Telegram og andre MCP-servere.
- Rettet: `sammenlign_liste` fejlede helt, hvis der kun var login til den ene butik.
- Rettet: kommandoerne gik ned i Windows-terminaler, der ikke kører UTF-8.

## 0.28.0 (9/11-2026)

- Nyt navn: **ugeplan-mcp**. Kommandoen `handle-mcp` virker stadig.
- Ugeplanen er generel: husstandens egne krav (økologi, kød, fisk) kommer fra profilen.
- Ny README, bidragsguide, sikkerhedspolitik og automatiske tests på GitHub.

## 0.27.x (7/11-2026)

- **Levering:** frister hos nemlig og Bilka, kun hjemlevering. Planen starter ved den første aftensmad, varerne kan nå. Botten sender den billigste leveringstid og bestillingsfristen.
- **Aftenerne før levering:** Claude trækker selv fra køleskabet, hvad de retter bruger.
- **Telegram:** svar vises på alle telefoner, og ugens menu fastgøres med links til opskrifterne.
- Faste måltider vises med indhold og antal dage. Fryservarer markeres kort, fx "(rådyr fra egen fryser)".

## 0.20–0.26 (6/11-2026)

- Favoritretter, basisvarer som system, mængdetilbud på holdbare varer.
- Ny ret, når en vare ikke kan købes, så den passer til profilen.
- Pålidelig sammenligning af butikkerne og deling mellem dem, når det kan betale sig.

## 0.10–0.19 (6/11-2026)

- Ugeplan i fire trin med godkendelse og "bestil".
- Telegram-bot til hele husstanden, gratis. Ønsker fra Telegram huskes i profilen.
- Opskrifter fra Valdemarsro, Arla, DR Mad, Madens Verden, HelloFresh og Årstiderne.
- Ny kode bruges uden at genstarte Claude Desktop.

## 0.1–0.9 (4.–5/11-2026)

- nemlig.com og BilkaToGo: søg, tilbud, kurv, leveringstider og ordrer.
- Sammenligning af en hel indkøbsliste med gebyrer, mængder og økologi.
- Beholdning, profil, budget og købsmønster.
