# Score Snapshot 0.1: läsintegration

Status: första skrivskyddade implementationen i music21-mcp 0.2.0 och
musescore-mcp 1.3.0. Ögonblicksbilder ändrar inte originalpartituret.
Ingen synkronisering, ändringsplan eller förlustfri MusicXML-rundresa ingår.

## Användning via MCP

Fristående fil:

1. `document_open(path="/explicit/path/score.musicxml")`.
2. `document_events(document_id=..., require_features=["timing", "ties"])`.
3. Följ `next_offset` till null. Använd `object_get`, `object_query` och
   `object_schema` för fortsatt navigation.
4. `document_close(document_id=...)` när dokumentet är färdigläst.

Samarbete med ett öppet MuseScore-partitur:

1. Anropa MuseScore-MCP:ns
   `export_score_snapshot(path="/explicit/path/new-snapshot.json")`.
   Katalogen ska finnas och filen får inte redan finnas. Verktyget läser
   det aktuella partituret och skriver artefakten i Python; det sparar inte
   MuseScore-dokumentet och anropar inte `writeScore`.
2. Skicka kvittensens `path` direkt till
   `document_open_snapshot(path=...)` i music21-mcp. Agenten ska inte skriva
   om noter eller JSON mellan verktygsanropen.
3. Kontrollera `pitch_basis`, `coverage` och `warnings`. För den direkta
   MuseScore-vägen kan exempelvis `require_features=["voices", "ties",
   "lyric_spans"]` användas i `document_events`.
4. Läs analysmodellen. Gör inga antaganden om att MuseScore fortfarande
   motsvarar filen om originalet senare har ändrats.

Artefakten är lokal. Transport mellan olika datorer ingår inte. Varje
MCP-projekt distribuerar eget kontrakt och kräver inte moderrepot vid körning.

## Format och identitet

Maskinläsbart schema finns i paketets `score-snapshot.schema.json` och
modellerna i [score_snapshot.py](../src/music21_mcp/score_snapshot.py).
Semantiska referens- och tidskontroller görs också i Python; JSON Schema
uttrycker inte alla dessa kontroller.

Toppnivån innehåller `format="score-snapshot"`, `version="0.1"`,
`snapshot_id`, `source`, `pitch_basis`, `coverage`, `warnings`, `parts`,
`staves`, `measures`, `events` och `contexts`. Okända fält och andra versioner
avvisas. Formatet beskriver noterad tidslinje, utan uppspelning av repriser.

- Tider är `{numerator, denominator}` i fjärdedelsenheter. Nämnaren är
  positiv, talen är heltal inom JavaScripts exakta heltalsområde.
- Varje event har absolut `onset`, faktisk `duration`,
  `notated_duration` och en ordnad lista tupletpar `actual`/`normal`.
  Produkten av noterad längd och tupletförhållanden måste ge faktisk längd.
- En paus har tom `tones`; ett ackord har alla sina toner i samma event.
  Tonerna har egna ID:n, `step`, `alter`, `octave`, `tie_back` och
  `tie_forward`. Alterationer är heltal från −3 till 3.
- `pitch_basis` gäller samtliga toner i ögonblicksbilden. Den direkta
  MuseScore-exporten ger klingande tonhöjder och stavning från `tpc1`,
  oberoende av visningsläget Concert Pitch. MusicXML-vägen ger normalt
  skrivna tonhöjder. Jämför dem inte som likvärdiga för transponerande instrument.
- Textverser är 1-baserade. `span` är melismans längd i samma tidsenhet,
  noll betyder ingen uttrycklig förlängning och null betyder okänd längd.
  Texten är ren text; typografi bevaras inte.
- Taktens `ordinal` är 1-baserad strukturordning. `label` är separat och
  kan vara null. I rekonstruerade music21-modeller används ordinal som
  Measure.number; originaletiketten finns kvar i eventvyn.
- Röster är opaka strängar. MuseScores röster serialiseras som `"0"`–`"3"`.
  MusicXML-röstnummer kan vara andra strängar; `"implicit"` anger en
  händelse utan bevarad uttrycklig Voice-kontext i music21.

`source.revision` är SHA-256 över kompakt, nyckelsorterad UTF-8-JSON med
`snapshot_id` och själva revisionsfältet ersatta av tomma strängar.
Kontrollsumman upptäcker ändrat innehåll och kontrolleras vid öppning.
Den är ingen autentisering och ingen kontroll av det levande partituret.
Native-dokumentets ID är tills vidare null; snapshots har egna ID:n.

Objekt-ID:n i music21 är fortfarande dokumentägda sessionshandtag.
`document_events` ger ett separat ID per musikalisk förekomst och per
ackordston, plus `object_id` för navigation. `source_refs` i `object_get`
och sökträffar kopplar tillbaka till dessa ID:n. Ett delat music21-objekt
kan ha flera källreferenser; välj förekomst med hjälp av eventvyn.
För MusicXML skapas projektionen och referenserna vid första `document_events`.

## Täckning och begränsningar

Varje egenskap har `complete`, `partial`, `unsupported` eller `unknown`.
`require_features` kräver `complete`; andra statusar ger
`insufficient_coverage`. Okända egenskaper ger `invalid_feature`.

Direkt MuseScore-export bevarar uttryckliga röster, exakta tider,
ackordstoner, klingande tonstavning, bindningar, text och melismalängder.
Nästlade tupletförhållanden överförs. Tonarter, klaver, instrumenttransponering,
spanners, layout och ljud överförs ännu inte. Global nominell taktart ingår,
men lokal taktart gör att metertäckningen är `partial`.

Prydnadsnoter, korsande notsystem, aktiva oktavlinjer, slagverksstämmor,
mikrotonala/icke-standardiserade förtecken och toner med icke-noll stämning
avvisas av MuseScore-exportören. De får inte förenklas
tyst. Granskning i verkligt MuseScore återstår; offline-modellen verifierar
inte native-egenskaper eller layout.

MusicXML-projektionen beskriver music21-modellen, inte en verifierat
förlustfri tolkning av originalfilen. Täckningen av röstidentitet är `partial`:
music21 kan platta ut en ensam röst vid uppdelning av ett flersystemsparti.
Melismalängder är `unknown`; parsern ger ingen motsvarande egenskap på Lyric.
Originalgruppering av PartStaff bevaras inte i projektionen. Grundläggande
tonarter, G/F/C-klaver och instrumenttransponering överförs som kontextposter.
Prydnadsnoter, Unpitched, mikrotoner, oktavlinjer, icke-standardiserade bindningar
och tupleter med olika notenheter ger uttryckliga fel vid projektion.
Metertäckning är `partial`; modellen överför taktens nominella taktart,
inte alla tänkbara taktartsbyten inom takten.
Övrig notation utanför kärnan har ingen fullständighetsgaranti.

Gränser: 20 MiB artefakt, 100000 events i kontraktet, 1024 notsystem,
100000 taktförekomster och 16 tupletnivåer. Första native-exportören har
lägre gränser: 10000 events, 100000 skannade segment/takter och 2 Mi
JavaScript-tecken före transport. För stora partitur ger fel, inte trunkering.
Eventvyn har `limit=1..100`, `max_bytes=1024..262144` och `next_offset`.
Bytegränsen avser kompakt JSON, utan MCP:s omslag och eventuell textdubblering.

## Utveckling och kontraktstester

Kontraktet distribueras tills vidare som identiska vendorerade modell- och
schemafiler i båda projekten. Ändra modellen, generera schemat med
`Snapshot.model_json_schema()` och synkronisera kopiorna. Ett separat paket
kan införas när kontraktet har stabiliserats.

I moderrepot kontrollerar `python3 dev/check-score-contract.py` modell,
schema och den gemensamma generiska JSON-fixturen. Den oberoende
`examples/scores/snapshot-core.musicxml` jämför noter, tid, bindningar och
text med fixturen; röst- och melismaskillnader kontrolleras separat.

`musescore-mcp/.venv/bin/python dev/test-score-bridge.py` i moderrepot kör
båda riktiga stdio-servrarna från en tom katalog, med produktionspluginens
funktioner mot en modellerad native-miljö. Kontrollera riktiga MuseScore
separat innan denna integration betraktas som live-verifierad.
