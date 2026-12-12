# LVS Citadel — guida per gli amministratori

Per chi gestisce una flotta di tablet LVS da Citadel: dal primo avvio di un'istanza nuova
all'installazione di un tablet, il lavoro di tutti i giorni e i tablet in difficoltà.
L'installazione di Citadel è nel [README](../README.md#deploy); come funziona dentro è in
[design.md](design.md). [English](guide.md).

- [1. I pezzi](#1-i-pezzi)
- [2. Un'istanza nuova](#2-unistanza-nuova)
- [3. Preparare le immagini](#3-preparare-le-immagini)
- [4. Installare un tablet](#4-installare-un-tablet)
- [5. La flotta](#5-la-flotta)
- [6. Un tablet](#6-un-tablet)
- [7. Assistenza a distanza](#7-assistenza-a-distanza)
- [8. Sul posto: PIN del tecnico e manutenzione](#8-sul-posto-pin-del-tecnico-e-manutenzione)
- [9. Revocare e sbloccare](#9-revocare-e-sbloccare)
- [10. Utenti e sessioni](#10-utenti-e-sessioni)
- [11. Backup](#11-backup)
- [12. Quando qualcosa non va](#12-quando-qualcosa-non-va)

## 1. I pezzi

| | Cos'è |
|---|---|
| **Citadel** | Questo pannello. Emette le licenze, costruisce l'immagine di ogni tablet e manda ai tablet stato e comandi, tutto firmato con la **chiave dell'istanza**. |
| **LVS Sentinel** | L'app dentro ogni tablet. Attiva il tablet, applica le impostazioni, esegue i comandi di Citadel e blocca il tablet se la licenza viene revocata. |
| **Licenza** | Una per tablet: il suo numero (`0001`, `0002`, …) *è* l'ID del tablet, stampato sullo sfondo. |
| **Release di LvOS** | Il sistema operativo, uguale per tutti i tablet (`2026.12.8`). Da questa Citadel crea un **archivio base** e, per ogni licenza, una piccola **immagine del tablet** sopra di esso. |
| **lvs-installer** | Il programma per Linux, Windows e macOS che scrive i due archivi su un tablet via USB. |

Il tablet parla con Citadel da solo: ogni 5 minuti, e subito tramite un canale in tempo reale
finché è online. Sulla rete del tablet non va aperto nulla.

## 2. Un'istanza nuova

1. **Primo avvio.** Citadel scrive nel log un codice di configurazione monouso
   (`docker compose logs web`). Apri l'indirizzo pubblico, inserisci il codice, dai un nome
   all'istanza, controlla l'URL pubblico e crea l'account **Owner**. Per spostare un'istanza
   esistente su un server nuovo scegli invece *Da un backup* (§11).
2. **Proteggi il tuo account** (*Il tuo account*): aggiungi una **passkey** (impronta, volto, chiave
   di sicurezza) o un'**app di autenticazione**. Le passkey sono legate all'indirizzo
   dell'istanza: se l'URL pubblico cambia, vanno aggiunte di nuovo.
3. **Backup** (*Amministrazione → Backup*): scegli la passphrase. Da quel momento Citadel fa
   un backup cifrato ogni notte (§11).
4. **Admin** (*Amministrazione → Utenti*): aggiungi le altre persone. Un Admin può fare tutto
   tranne utenti, impostazioni dell'istanza, backup, terminale e tunnel adb.

La **Panoramica** mostra i *Primi passi* finché non sono tutti fatti: ogni passo porta dove si
fa. Chiudili con ✕ quando non servono più.

La scheda **Istanza pronta?** nella Panoramica controlla ciò da cui dipendono i tablet:
l'indirizzo pubblico (HTTPS con un certificato valido e una risposta da Citadel, controllato ogni
10 minuti o con *Ricontrolla*), una release del sistema con il suo archivio base, LVS Sentinel
nel catalogo, gli sfondi, i backup, lo spazio su disco e i lavori in background. Ogni problema
dice cosa non va e porta dove si risolve; quando è tutto a posto si riduce a una riga.

## 3. Preparare le immagini

1. **Release di LvOS.** Arriva come pacchetto, `lvsos-<release>.zip` (creato dalla cartella
   della release con `citadel pack-release <cartella>`). In **Immagini → Release del sistema →
   Aggiungi una release del sistema** (Proprietario) trascinalo nella pagina, oppure incolla
   l'indirizzo da cui scaricarlo. Il caricamento va a pezzi e riprende se si interrompe:
   scegli di nuovo lo stesso file. Citadel controlla ogni partizione mentre la estrae, poi la
   release compare nell'elenco (funziona anche copiare la cartella in `data/os/<release>/` sul
   server). Premi *Crea l'archivio base*: `base-<release>.lvsimg` (circa 1,6 GB) è uguale
   per tutti i tablet e si scarica una volta per PC. Mentre una creazione è in corso, la sua riga mostra il passo, una
   barra, la percentuale e il tempo che manca (anche nella scheda del browser); *Avvisami
   quando è pronta* chiede al browser una notifica alla fine.
2. **App** (**App**): carica gli APK, prima **LVS Sentinel** (c'è sempre), poi le app da
   preinstallare. Di ogni app si usa la versione più recente.
3. **Sfondi** (facoltativi): un modello per schermata più il numero del tablet, che Citadel ci
   scrive sopra a ogni immagine. In **Immagini → Sfondi** (Proprietario) aggiungi
   un'immagine per la schermata Home e una per quella di blocco (PNG, JPEG o WebP, meglio se
   1280 × 800) e, se vuoi, un font. Poi scrivi il testo (`{license}` diventa il numero), fai
   clic sull'immagine dove deve stare e regola dimensione, colore, spaziatura e
   allineamento: l'anteprima segue subito, con il numero di una licenza vera. Non cambia
   nulla finché non premi *Salva*. Senza sfondi le immagini tengono quelli di Android.
   Ricrea le immagini dopo una modifica.
4. **L'immagine del tablet.** Nella pagina della licenza, scheda **Licenza → Immagine del
   dispositivo**: scegli release e app, poi *Crea l'immagine*. Bastano pochi secondi; il
   risultato (`0001-N.lvsimg`, decine di MB) compare sotto, pronto da scaricare, con il
   riquadro **Installa sul tablet**: l'installer per il tuo sistema, i due archivi e i comandi
   da copiare, con i nomi veri dei file.

L'immagine contiene l'**indirizzo pubblico** dell'istanza: è così che il tablet trova Citadel.
Una release chiusa (tutti i tablet consegnati: debug USB spento) ha bisogno di un indirizzo
che il tablet possa raggiungere, quindi Citadel si rifiuta di crearla finché l'indirizzo è
sul suo stesso computer (`localhost`, `127.0.0.1`); solo le release di sviluppo possono usarlo.

Le app scelte fanno parte del sistema: dal tablet non si disinstallano, ma si aggiornano (§6).

**Quale immagine c'è sul tablet.** La scheda dell'immagine nella licenza dice cosa ha il
tablet ("Sul tablet: 2026.12.8 · immagine #22") e gli elenchi segnano quell'immagine *sul
tablet*. Le immagini create da Citadel 0.5 portano il loro numero e Sentinel 0.11 lo
comunica, quindi la corrispondenza è esatta; prima Citadel la deduce dalla release che il
tablet comunica. Quando è pronta un'immagine più recente di quella licenza, la scheda lo dice.

**Spazio.** Ogni immagine resta finché non la togli. *Immagini → Immagini recenti dei
dispositivi → Spazio* elenca cosa si può togliere: le immagini più vecchie di ogni licenza
(si tengono la più recente e quella sul tablet), le build non riuscite e gli archivi base
che nessuna immagine tenuta usa (quello della release più recente resta sempre). *Libera …*
(Proprietario) le elimina dopo una conferma; il registro tiene l'elenco.

## 4. Installare un tablet

**Serve**: il tablet con il **bootloader sbloccato**, un cavo USB, un PC con
[`lvs-installer`](../installer/) e i platform-tools di Google, l'archivio base e l'immagine del
tablet, il codice di attivazione della licenza (foglio stampato o pagina della licenza).

1. **Licenza.** *Licenze → Nuova licenza*: numero, nome (per esempio la stanza) e note. La
   pagina mostra il **QR di attivazione** e *Stampa*. Per più tablet scegli *Quante* (fino a
   100): Citadel usa i primi numeri liberi da quello indicato e `{n}` nel nome diventa 1, 2,
   3… ("Aula {n}"); poi *Stampa i loro QR* apre un foglio con sei codici per pagina A4, da
   ritagliare. *Licenze → Stampa i codici* fa lo stesso con tutti i codici non ancora usati.
Il modo più semplice è l'**installer grafico**: aprilo con un doppio clic, scegli *Accedi a
Citadel* (o un file `.lvsimg` già scaricato, anche trascinandolo nella finestra) e segui i
passi; alla fine mostra il QR di attivazione e, se sei entrato in Citadel, resta in attesa
finché il tablet usa la licenza. Testi troppo piccoli (schermi HiDPI, Hyprland)? Avvialo con
`lvs-installer --scale 1.5` o con la variabile `LVS_INSTALLER_SCALE=1.5` (da 0.5 a 3). Su Windows e macOS il primo avvio chiede
conferma perché il programma non è firmato (Windows: *Ulteriori informazioni → Esegui
comunque*; macOS: clic destro → *Apri*). Su Linux serve WebKitGTK 4.1; senza, usa il file
`-cli`, che ha gli stessi comandi qui sotto. Se il tablet non viene trovato apri *Impostazioni
› Diagnostica* (o `lvs-installer doctor`). Gli stessi passi da riga di comando:

2. **Fastboot.** Tablet spento; tieni **Volume giù + Accensione**, lascia Accensione al logo
   Lenovo e tieni Volume giù finché compare la schermata fastboot. Collega il cavo.
   **Gli archivi.** Il modo più semplice: entra in Citadel dal PC con un codice, e l'installer
   scarica da solo le immagini giuste (solo la prima volta, poi le tiene in cache):
   ```
   lvs-installer login citadel.esempio.it     # mostra un codice: aprire citadel.esempio.it/connect e scriverlo
   lvs-installer flash --license 0001 --mode new
   ```
   L'accesso dell'installer può scaricare immagini e mostrare o rinnovare i codici di attivazione,
   dura 30 giorni e si chiude da *Il tuo account → Installer collegati*. In alternativa scarica a mano l'archivio base (*Immagini*) e
   l'immagine del tablet (pagina della licenza) in una cartella e lancia l'installer da lì:
   li trova da solo, senza nomi di file.
3. **Controlla** gli archivi senza scrivere nulla (il riquadro nella pagina della licenza ha
   questi comandi pronti da copiare). Mostra anche l'indirizzo di Citadel che userà il tablet:
   ```
   lvs-installer check --base base-2026.12.8.lvsimg --device 0001-3.lvsimg
   ```
4. **Scrivi.** Prima installazione, **cancellando tutto il tablet** (per confermare scrivi
   `ERASE <seriale>`):
   ```
   lvs-installer flash --base base-2026.12.8.lvsimg --device 0001-3.lvsimg --mode new
   ```
   Senza `--mode new` i dati del tablet restano: è così che un tablet passa a una release o
   a un'immagine nuova.
5. **Primo avvio.** Il tablet riparte nella procedura LVS: lingua, Wi-Fi, poi **Licenza LVS**:
   inquadra il QR (o digita il codice). Serve la rete per raggiungere Citadel. Poi data e ora
   e il blocco schermo, che sceglie l'utente.
6. A fine procedura Sentinel applica il profilo: impostazioni, Home, sfondi. Il tablet
   compare in **Tablet**, online.

Un codice di attivazione vale una volta. Per attivare di nuovo la stessa licenza (dopo un
ripristino di fabbrica o su un tablet sostitutivo) emettine uno nuovo: **Licenza →
Attivazione**.

## 5. La flotta

**Tablet** mostra una scheda per tablet: online o no, batteria, ultimo contatto, rete, Sentinel.

- **Etichette.** Le etichette colorate raggruppano i tablet (piano, cliente, stanza…).
  *Gestisci etichette* le crea, rinomina, ricolora ed elimina; i bottoni sopra le schede
  filtrano per etichetta. Un tablet può averne più d'una.
- **Selezione.** La casella in alto a destra di una scheda la seleziona; quando c'è già
  qualcosa di selezionato, anche un clic sulla scheda seleziona (Maiusc per un intervallo,
  Esc per azzerare). *Seleziona visibili* prende tutte le schede del filtro.
- **Azioni sulla selezione** (*Azione* nella barra in basso): messaggio a schermo, riavvio,
  spegnimento, luminosità, volume, spegnimento dello schermo, fuso orario, rete Wi-Fi,
  installazione o rimozione di un'app, kiosk, manutenzione. La conferma dice quanti tablet
  raggiunge e quanti sono offline: la ricevono quando si ricollegano. Una pagina segue
  l'azione tablet per tablet; *Azioni recenti* tiene le ultime.
- **Ricerca** (Ctrl+K, ⌘K su Mac, o *Cerca* nella barra laterale): un tablet per numero,
  nome, note, seriale o etichetta; etichette, app, utenti, pagine e azioni come *Nuova
  licenza*. Invio apre, Ctrl+Invio apre in una nuova scheda.

**Versioni delle app su ogni tablet.** *App → Sui tablet* mostra, per ogni app del catalogo,
la versione che ha ogni tablet attivo (verde: aggiornata, ambra: più vecchia, blu:
aggiornamento inviato, —: non installata, ?: non ancora comunicata). Le app con versioni
vecchie sono elencate con i loro tablet: *Aggiorna N* invia la versione più recente a quei
tablet, *Aggiorna tutto* lo fa per tutte le app insieme. Ognuna è un'azione su più tablet,
seguita tablet per tablet (§5).

## 6. Un tablet

La pagina della licenza ha in alto lo stato del tablet dal vivo e **Azioni** (riavvio,
messaggio, schermata…), poi le schede:

| Scheda | Cosa c'è |
|---|---|
| **Panoramica** | Dispositivo, versioni, indirizzo, storico di batteria e memoria, attività recente |
| **Impostazioni** | Luminosità, volume, spegnimento schermo, fuso orario, nome Bluetooth, reti Wi-Fi (aggiungi, modifica, togli; una modifica che isola il tablet si annulla da sola dopo 10 minuti), indirizzo di Citadel. **Controllo**: manutenzione, kiosk, PIN del tecnico |
| **App** | Tutte le app del tablet: installa o aggiorna dal catalogo, rimuovi, attiva o disattiva, apri, chiudi, permessi, blocco della disinstallazione |
| **Assistenza** | Schermo remoto, file, terminale, log di sistema, stackshot, tunnel adb, storico dei comandi (§7) |
| **Registro** | Tutto quello che è successo al tablet, chi l'ha fatto e quando |
| **Licenza** | Nome e note, attivazione, immagine del tablet, **Zona pericolosa** (revoca) |

**Kiosk** (*Impostazioni → Controllo → Kiosk*): spento (predefinito), *scorciatoia* (una pagina
web come app nella Home) o *fisso* (il tablet mostra solo quella pagina, anche dopo un
riavvio). Per uscire da un kiosk fisso sul posto: tieni **Volume su + Volume giù** per 3
secondi, poi il PIN del tecnico.

## 7. Assistenza a distanza

Tutto in **Assistenza**, con il tablet online:

- **Schermo remoto**: lo schermo del tablet nel browser. Parte *solo visione*; attiva
  *Controllo* per toccare, scrivere e usare i tasti. Sul tablet non compare nulla.
- **File**: la memoria del tablet (Download, Immagini, …). Trascina file e cartelle sulla
  pagina per caricarli; scarica file, o più file insieme in uno zip; rinomina, sposta, elimina.
- **Terminale** (Owner): una shell sul tablet, con i permessi di Sentinel. Ogni riga digitata
  finisce nel registro.
- **Log di sistema**: le ultime righe, filtrate per livello o testo; *Log completo* legge
  tutte le app e il sistema.
- **Stackshot**: per un problema difficile da cogliere. Il tablet si misura ogni mezzo secondo
  per 15 s, 1 min o 5 min, fa screenshot e raccoglie i log; Citadel ne ricava un breve elenco
  di problemi. *Scarica* tiene il pacchetto intero.
- **Tunnel adb** (Owner, tablet in manutenzione con debug wireless): adb e scrcpy da un PC
  ovunque. *Apri un tunnel* dà un token, mostrato una volta sola; sul PC:
  ```
  lvs-installer adb-tunnel --citadel https://citadel.example.org --token lvt_… --scrcpy
  ```
- **Schermata** (*Azioni*): una foto dello schermo, conservata nella storia del tablet.

## 8. Sul posto: PIN del tecnico e manutenzione

Fuori dalla manutenzione il tablet è protetto: niente ripristino di fabbrica, niente
installazioni, niente modifiche a data, lingua, account o impostazioni di sistema, USB solo
per la ricarica.

- **PIN del tecnico.** Si imposta in *Impostazioni → Controllo → PIN del tecnico* (per tablet).
  Arriva al tablet solo come hash. Dopo 5 tentativi sbagliati il tablet fa aspettare prima di
  chiederlo di nuovo.
- **Manutenzione**: toglie le protezioni per un po': 15 minuti, 1 ora, 1 giorno, o finché non
  si termina; a scelta con il debug USB.
  - **Sul tablet**: apri **LVS Sentinel** (o il riquadro rapido *LVS*) → *Avvia la
    manutenzione* → PIN.
  - **Da Citadel**: *Impostazioni → Controllo → Manutenzione*.
  - Finisce all'ora scelta, con *Termina* nella notifica del tablet, o da Citadel.

## 9. Revocare e sbloccare

**Revoca** (*Licenza → Zona pericolosa*): al prossimo contatto il tablet si blocca con una
schermata a tutto schermo con il suo numero, e resta bloccato anche offline e dopo i riavvii.
Mentre è bloccato contatta Citadel ogni minuto.

**Sblocco**, in tre modi:
- **Online**: *Sblocca* nella pagina della licenza; il tablet si sblocca entro un minuto.
- **QR**: la pagina della licenza mostra un QR di sblocco; sul tablet, *Sblocca con QR*.
- **Codice**: il codice di 12 caratteri della stessa pagina, da inserire sul tablet con
  *Inserisci il codice*. Funziona senza rete.

## 10. Utenti e sessioni

- **Ruoli**: un **Owner**, quanti **Admin** servono (§2). *Amministrazione → Utenti* aggiunge un
  Admin con una password temporanea da consegnare, e può reimpostare password o secondo
  fattore, disattivare, eliminare o disconnettere un utente.
- **Sessioni** (*Il tuo account → Sessioni attive*): dove hai fatto l'accesso, con browser, indirizzo,
  come e quando. Chiudi una sessione che non riconosci, o *Esci da tutte le altre*, poi cambia
  la password. Chiudere una sessione chiude anche un terminale o uno schermo remoto aperti da lì.
- **Registro**: ogni azione, accessi compresi, per categoria, utente e tablet, con ricerca.
- **La password dell'Owner non si reimposta da fuori Citadel.** Dai all'Owner una passkey
  oltre alla password, e tieni la password in un gestore di password.

## 11. Backup

- **Ogni notte** verso le 03:00 Citadel scrive un backup cifrato in `data/backups/` e lo
  controlla rileggendolo. *Amministrazione → Backup* sceglie quanti tenerne (predefinito 7) e
  permette di farne uno subito e di scaricarlo. **Copia quella cartella fuori dal server** con
  i tuoi strumenti: un backup sullo stesso disco non sopravvive al disco.
- **La passphrase** apre ogni backup e non si recupera: tienila fuori da Citadel, in un
  gestore di password.
- Un backup contiene licenze, utenti, chiave dell'istanza, app, sfondi e schermate. Non
  contiene le release di LvOS e le immagini costruite: ricopia le release, poi ricostruisci.
- **Ripristino su un server nuovo**: avvia un Citadel vuoto, scegli *Da un backup* nella prima
  configurazione, carica il file e inserisci la passphrase. Torna anche la chiave
  dell'istanza, quindi i tablet continuano a fidarsi di Citadel: punta il dominio sul server
  nuovo e si ricollegano da soli. *Prova un backup* controlla che un file si apra, senza
  toccare nulla.

### Avvisi sul telefono

*Amministrazione → Avvisi* (Proprietario) invia una notifica tramite [ntfy](https://ntfy.sh)
quando serve il tuo intervento: un tablet offline da più di un tempo scelto (1 ora di
default), la batteria scarica, un tablet revocato che si fa sentire di nuovo (perso o
rubato?), un'immagine o un'importazione non riuscita, un backup notturno non riuscito, poco
spazio su disco, l'indirizzo pubblico che non risponde, molti codici di attivazione
sbagliati. Sono **spenti di default**: attivali, incolla l'URL dell'argomento (per esempio
`https://ntfy.sh/` seguito da un nome difficile da indovinare, o un tuo server ntfy) e, per
un argomento protetto, un token di accesso o utente e password. Basta questo: nell'app ntfy
del telefono iscriviti allo stesso argomento e premi *Invia una prova*. Ogni problema arriva
una volta quando inizia, mai ripetuto mentre dura; ogni tipo si può spegnere ("tornato
online" parte spento). La pagina elenca gli ultimi messaggi e quelli che non è riuscita a
inviare.

## 12. Quando qualcosa non va

Dal tablet: la schermata di **LVS Sentinel** (icona LVS, o la tessera rapida "LVS") dice
perché non raggiunge Citadel e cosa fare; in manutenzione mostra anche i dettagli (numero
dell'immagine, indirizzo, ultimo tentativo, data del tablet, codice dell'errore). Gli stessi
messaggi compaiono nel passo della licenza se l'attivazione non riesce.

### Attivazione e collegamento

| Cosa dice il tablet | Cosa fare |
|---|---|
| *Non è collegato a nessuna rete* | Collegalo al Wi-Fi: nel passo della licenza con *Wi-Fi*, dopo in manutenzione (§8). |
| *La data del tablet è sbagliata* | Un tablet rimasto scarico a lungo può ripartire dal 1970 e allora ogni certificato sembra non valido. Imposta data e ora, oppure lascia che le prenda dalla rete, e riprova. |
| *Il certificato di Citadel non è valido* | Il reverse proxy deve servire un certificato HTTPS valido (per esempio Let's Encrypt) proprio per il dominio scritto nell'immagine; un certificato autofirmato o per un altro nome non va. |
| *Il nome non si trova* | Il dominio non esiste ancora o questa rete non lo risolve (DNS della rete, DNS privato di Android). |
| *Non risponde* / *rifiuta la connessione* | Citadel non è raggiungibile da quella rete: firewall, inoltro delle porte, proxy spento. Da un telefono sulla stessa rete apri `https://<dominio>/healthz`. |
| *Il proxy non raggiunge Citadel* | Il proxy risponde ma il container no: è fermo o si sta riavviando (`docker compose ps`, `docker compose logs web`). |
| *A quell'indirizzo non c'è un Citadel* | Il dominio porta a un altro servizio. Correggi il proxy, oppure in manutenzione cambia *Indirizzo di Citadel*. |
| *La risposta non viene dall'istanza di questo tablet* | L'indirizzo porta a un altro Citadel (per esempio uno di prova): il tablet si fida solo della chiave dell'istanza che ha costruito la sua immagine. |
| *Il codice non è valido o è già stato usato* | Il codice è stato riemesso o è già stato usato: emettine uno nuovo (§4). Dopo 5 errori in 10 minuti arriva anche l'avviso *attivazioni non riuscite*. |
| *Questo codice appartiene alla licenza N* | Hai scansionato il foglio di un altro tablet: ogni immagine accetta solo la sua licenza. |
| *Questa licenza è stata revocata* | Riattivala dalla sua pagina, poi emetti un codice nuovo. |

### Installazione (lvs-installer)

| Cosa vedi | Cosa fare |
|---|---|
| *found 0 devices* / *not in fastboot mode* | Porta il tablet in fastboot come al §4 e ricollega il cavo (meglio una porta USB diretta, non un hub). Su Linux, se `fastboot devices` funziona solo con `sudo`, manca la regola udev per il tuo utente: *Impostazioni › Diagnostica → Installa la regola*, o `sudo lvs-installer doctor --install-udev`; su Windows serve il driver USB di Google. |
| *found 2 devices* | Collega un tablet alla volta, oppure usa `--serial`. |
| *the image is for …* | L'immagine è per un altro modello di tablet. |
| *about 5 GB free needed* | Le immagini si scompattano in una cartella temporanea: libera spazio o usa `--workdir`. |
| *The tablet is in an intermediate state* | il cavo si è staccato a metà: rilancia lo stesso comando. |
| *system partition differs* (con `verify`) | Sul tablet c'è un'altra immagine: reinstalla quella giusta. |
| Dopo l'installazione il tablet chiede di nuovo la licenza | È normale con `--mode new` e dopo un ripristino di fabbrica: usa il codice della licenza (§4). |

### Citadel

| Cosa vedi | Cosa fare |
|---|---|
| Tablet offline | Controlla il suo Wi-Fi sul posto. Quando torna si rimette in pari da solo: i comandi aspettano. |
| I comandi ci mettono sempre circa 5 minuti anche con il tablet online | Il canale in tempo reale non passa: nel reverse proxy mancano i WebSocket ([README](../README.md#deploy)). |
| Schermo remoto, file o terminale non si collegano | Stessa causa: i WebSocket nel reverse proxy. |
| Una modifica al Wi-Fi è stata *annullata* | Con le nuove impostazioni il tablet non ha raggiunto Citadel per 10 minuti ed è tornato a quelle di prima, come previsto. |
| *Immagini* avvisa che l'indirizzo è locale | Un'immagine costruita con `localhost` o un IP privato non raggiungerà Citadel fuori da quella rete: in *Amministrazione → Istanza* imposta come URL pubblico il dominio HTTPS, poi ricostruisci. |
| Una build è fallita | Il messaggio è sulla build; spesso la cartella della release è incompleta o manca LVS Sentinel in **App**. |
| Un'importazione di release si è interrotta | Ricarica la pagina e scegli di nuovo lo stesso file: riprende da dove era arrivata. |
| Il disco si riempie di immagini | *Immagini → Spazio* elenca cosa si può togliere (immagini vecchie, build fallite, archivi base non usati); quelle sui tablet restano. |
| *Amministrazione → Istanza* mostra un controllo in rosso | Anche `/healthz` risponde 503: database, chiave dell'istanza, lavori in background o spazio su disco. Sotto i 5 GB liberi il disco risulta quasi pieno, ma funziona. |
| Gli avvisi non arrivano | *Amministrazione → Avvisi → Invia una prova*: l'errore è sotto il pulsante. Controlla che l'app ntfy sia iscritta allo stesso argomento. |
