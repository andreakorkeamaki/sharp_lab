# Sharp Lab — rapporto di analisi e stabilizzazione

Data dell’analisi: 14 luglio 2026
Linea di lavoro: `codex/sharp-lab-stabilization`
Versione preparata: `0.2.0`

## Sintesi

Il progetto aveva tre prodotti parzialmente sovrapposti — CLI Python, interfaccia Studio e viewer separato — più un add-on Blender che trattava spesso l’output SHARP come un PLY generico. Il problema principale non era il modello Apple, ma il confine poco chiaro tra applicazione, runtime ML, modello, viewer e pacchetti di release.

La versione 0.2.0 usa un solo flusso operativo:

1. Studio o CLI crea un job SHARP;
2. il job usa il runtime Apple SHARP fissato a un commit preciso;
3. stato, log e output vengono salvati nello stesso workspace;
4. Studio visualizza il PLY localmente, senza CDN;
5. orientamento, pruning ed export creano nuovi artefatti tracciati;
6. Blender importa gli attributi Gaussian reali e costruisce una preview a ellissoidi.

## Cosa non funzionava o era confusionario

### P0 — blocchi e distribuzione

- “Auto device” non era realmente automatico: alcuni percorsi partivano dalla CPU.
- Il runtime portatile era una virtualenv copiata. Le virtualenv contengono path assoluti e non sono un formato affidabile per un’app spostabile.
- Studio dipendeva da asset CDN. Una macchina offline poteva aprire la pagina ma non il viewer.
- La prima copia locale di Three.js era incompleta: dalla versione r178 `three.module.js` richiede anche `three.core.js`.
- Spark usa un modulo WASM incorporato; una CSP troppo stretta bloccava il caricamento `data:` e lasciava il viewer in errore.
- La licenza separata del checkpoint Apple non veniva esposta e accettata in modo versionato.
- Su Windows l’app frozen poteva tentare di scrivere accanto all’eseguibile, quindi anche dentro `Program Files`.
- La firma macOS avveniva prima dell’iniezione del runtime nell’app. Aggiungere file dopo `codesign` invalida il bundle firmato.
- Le release proponevano Full/Lite, runtime, Python, viewer e add-on senza una scelta consigliata unica.
- Era dichiarato un pacchetto Intel Mac non realmente costruibile: Apple SHARP fissa PyTorch 2.8 e PyPI non pubblica wheel macOS x86_64 per quella versione.

### P1 — uso quotidiano

- L’inferenza web era sincrona e il progresso mostrato non rappresentava lo stato reale.
- Non esistevano cancellazione, log live, coda a concorrenza controllata o recupero dei job interrotti.
- Gli ID potevano essere meno robusti in richieste ravvicinate.
- L’input dipendeva soprattutto da un path digitato; mancavano upload e drag-and-drop reali.
- Le rotazioni del viewer non diventavano un nuovo PLY persistente.
- Il pruning uniforme poteva eliminare Gaussian importanti.
- Blender non preservava in modo esplicito scala, rotazione, colore e opacità del formato Gaussian.

### P2 — coerenza e sicurezza

- `web_viewer/` duplicava una parte dello Studio e rendeva incerto quale UI fosse quella ufficiale.
- Gli artefatti venivano letti in memoria invece di essere inviati a stream con byte range.
- Il server non distingueva abbastanza chiaramente loopback e binding remoto.
- Le API di scrittura non avevano un contratto uniforme per origin, content type e dimensione del body.
- I pulsanti Theme/More e il preset Quality erano controlli senza una funzione reale.
- Le release non producevano un inventario standard delle dipendenze del runtime.
- README, nomi dei pacchetti e flussi di setup descrivevano più comportamenti storici insieme.

## Interventi P0 completati

- Device predefinito `auto`, tradotto nel `default` reale della CLI Apple SHARP.
- Runtime SHARP `PyInstaller --onedir`, senza virtualenv redistribuita.
- Cache runtime in cartelle utente scrivibili; nessuna scrittura necessaria nel bundle firmato.
- Workspace frozen:
  - macOS: `~/Library/Application Support/Sharp Lab`;
  - Windows: `%LOCALAPPDATA%\Sharp Lab`.
- Viewer interamente locale: Three.js, OrbitControls, `three.core.js`, Spark e relative licenze.
- CSP locale compatibile con il WASM incorporato di Spark, senza riaprire connessioni esterne.
- Licenza Apple mostrata prima dell’uso/download del checkpoint e accettazione salvata con versione del commit.
- Comandi CLI dedicati: `license-status` e `accept-model-license --yes`.
- Checksum SHA-256 per runtime e add-on; download verificati quando il manifest fornisce l’hash.
- SBOM CycloneDX del runtime e file SBOM separato negli asset di release.
- Firma Windows di app e runtime; macOS prepara runtime e manifest prima di firma/notarizzazione.
- Archivio macOS creato con `ditto` per conservare ticket, resource fork e permessi.
- Release supportate: Apple Silicon e Windows x64. Intel Mac è indicato esplicitamente come non supportato.
- Licenza MIT del progetto e `THIRD_PARTY_NOTICES.md` aggiunti.

## Interventi P1 completati

- Job asincroni persistenti con stati `queued`, `running`, `completed`, `failed`, `cancelled`, `interrupted`.
- Un solo job ML attivo alla volta per evitare contesa GPU.
- Log live incrementale, cancellazione del process group e manifest scritto atomicamente.
- Recupero dopo riavvio: i job rimasti attivi diventano `interrupted` senza perdere log o cartella output.
- ID con timestamp a microsecondi e suffisso UUID.
- Upload immagine, file picker e drag-and-drop, mantenendo anche il path diretto per cartelle.
- Rotazione persistente di posizione e quaternion Gaussian.
- Export `.splat` portatile a 32 byte per Gaussian.
- Pruning basato su opacità/volume con copertura spaziale a celle, non semplice campionamento uniforme.
- Import Blender ASCII/binary della struttura Gaussian e attributi:
  - `sharp_scale`;
  - `sharp_rotation`;
  - `sharp_euler`;
  - `sharp_color`;
  - `sharp_opacity`.
- Preview Blender Geometry Nodes tramite ellissoidi anisotropi.

## Interventi P2 completati

- `web_viewer/` rimosso: Studio è l’unica UI ufficiale.
- Vecchio discovery/preprocess/export non più esposto dalla CLI pubblica.
- Artefatti serviti a stream con supporto `Range`.
- Binding non-loopback rifiutato salvo `web.allow_remote = true` esplicito.
- Scritture HTTP protette da controllo Origin/Sec-Fetch-Site, limite JSON, content type e header di sicurezza.
- Upload limitato a 100 MB e nomi file sanitizzati.
- Rimossi controlli UI senza implementazione.
- Una sola build completa consigliata per ogni piattaforma supportata; runtime/Python/Blender sono asset avanzati.
- Pagina download in `docs/` collegata automaticamente alla release GitHub più recente.
- CI Python 3.9/3.11/3.12, controllo JS/offline, build wheel/sdist, build native, checksum e smoke test da archivio spostato.

## Architettura corrente

```text
Studio / CLI / Blender
        │
        ▼
SharpLabApplication
        │
        ▼
SharpIntegrationService ──► run.json + sharp.log + output/
        │
        ▼
runtime/run-sharp ──► sharp-runtime ──► Apple sharp predict
```

Il checkpoint non è incluso nei pacchetti. Viene scaricato soltanto dopo l’accettazione della licenza Apple e salvato nella cartella dati utente.

## Verifiche

Comandi previsti e verificati localmente:

```bash
python3.12 -m unittest discover -s tests -v
python3.12 -m compileall -q src scripts blender_addon tests
node --check src/sharp_lab/ui/static/app.js
node --check src/sharp_lab/ui/static/setup.js
node --check src/sharp_lab/ui/static/blender-addon.js
python -m build
```

La suite copre anche runtime finto end-to-end, cancellazione, crash recovery, checksum, licenza, pruning spaziale, quaternion, `.splat`, parser Blender, sicurezza HTTP, byte range e composizione degli archivi di release.

## Limiti rimasti, dichiarati

- Il modello Apple è solo per ricerca non commerciale secondo la sua licenza separata. Sharp Lab MIT non cambia quel vincolo.
- La preview Blender conserva i dati Gaussian e mostra ellissoidi orientati, ma non sostituisce un rasterizzatore Gaussian fotorealistico dedicato.
- Intel Mac non è supportato dal runtime fissato, perché manca la wheel PyTorch 2.8 macOS x86_64.
- Una release pubblica firmata richiede i certificati Developer ID/notarizzazione Apple e il certificato Windows nei GitHub Secrets.
- Se i certificati non sono presenti, il workflow pubblica esplicitamente una preview non notarizzata: firma ad-hoc su macOS e binari Windows non firmati. Gatekeeper o SmartScreen possono quindi chiedere conferma al primo avvio.

## Come si ottiene il download pubblico

1. configurare i secret di firma se si vuole una build notarizzata/Authenticode (facoltativo per la preview);
2. revisionare e unire il branch;
3. creare un tag `v0.2.0`;
4. lasciare completare `quality-and-release`;
5. verificare i tre gruppi di asset: app consigliata, runtime/add-on avanzati, checksum/SBOM;
6. pubblicare la pagina GitHub Pages da `docs/`.

Il workflow usa automaticamente i certificati quando disponibili; senza segreti di firma mantiene scaricabile la build di prova e dichiara chiaramente lo stato non notarizzato nelle note della release.
