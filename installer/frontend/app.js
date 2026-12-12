"use strict";
// LVS Installer — the page. Go does the work (window.go.main.App); this draws the steps of
// the approved "dopo" boards and reacts to the events Go sends.

const App = () => window.go.main.App;
const onEvent = (name, fn) => window.runtime.EventsOn(name, fn);

// ---------------------------------------------------------------- icons
const P = {
  gear: '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/>',
  check: '<path d="m5 12 5 5 9-10"/>', x: '<path d="M6 6l12 12M18 6 6 18"/>',
  copy: '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V5a2 2 0 0 1 2-2h8"/>',
  ext: '<path d="M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/>',
  pencil: '<path d="M4 20h4L19 9a2.8 2.8 0 0 0-4-4L4 16v4z"/><path d="m13.5 6.5 4 4"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>', upload: '<path d="M12 16V4M7 9l5-5 5 5M4 20h16"/>',
  folder: '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
  monitor: '<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/>',
  file: '<path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/><path d="M14 3v6h6"/>',
  back: '<path d="M19 12H5M11 6l-6 6 6 6"/>', warn: '<path d="M12 3 2 20h20L12 3z"/><path d="M12 10v4M12 17.5v.5"/>',
  logout: '<path d="M15 4h3a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2h-3M10 17l5-5-5-5M15 12H4"/>',
  qr: '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><path d="M14 14h3v3M21 14v.01M14 21h3M21 18v3h-1"/>',
  chev: '<path d="m9 6 6 6-6 6"/>', refresh: '<path d="M20 11a8 8 0 1 0-2.3 5.7M20 4v7h-7"/>',
  download: '<path d="M12 4v12M7 11l5 5 5-5M4 20h16"/>',
};
const ic = (n, size = 16, color = "currentColor", sw = 1.8) =>
  `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="${color}" stroke-width="${sw}" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${P[n]}</svg>`;

// ---------------------------------------------------------------- text
const T = {
  it: {
    steps: ["Inizio", "Immagine", "Dati", "Tablet", "Scrittura"], settings: "Impostazioni", next: "Continua", back: "Indietro",
    stepOf: "Passo {n} di 5", notLinked: "Non collegato a Citadel", recommended: "Consigliato",
    startH: "Come vuoi installare?", startS: "Puoi cambiare scelta in qualsiasi momento tornando a questo passo.",
    optCitadel: "Accedi a Citadel", optCitadelD: "Vedi le licenze di Citadel, scarichi l'immagine giusta e alla fine ottieni il QR di attivazione per il dispositivo. Tutto viene gestito in autonomia senza che tu debba fare nulla.",
    optLocal: "Usa un file .lvsimg", optLocalD: "Per installare senza rete: scegli un'immagine già scaricata, su questo computer o su una chiavetta. Dovrai comunque avere a disposizione una licenza per attivare il dispositivo.",
    signH: "Accedi a Citadel", signS: "Apri l'indirizzo, accedi con il tuo account, scrivi il codice e consenti l'accesso.",
    reachable: "raggiungibile", checking: "controllo…", addrPh: "citadel.esempio.it", editAddr: "Cambia indirizzo",
    openOn: "Apri su un telefono o un computer", clickHint: "Clic sull'indirizzo: si apre nel browser predefinito con il codice già inserito",
    waiting: "In attesa dell'approvazione · il codice scade tra {t}", expired: "Il codice è scaduto.", newCode: "Nuovo codice",
    signFoot: "L'accesso vale 30 giorni · si revoca da Citadel, Account › Installer collegati", copyCode: "Copia il codice",
    copyLink: "Copia l'indirizzo", copied: "Copiato", askAddr: "Scrivi l'indirizzo di Citadel e premi Invio.",
    imgH: "Quale immagine installare?", imgS: "Le licenze di {inst}. Se l'immagine è già in questa cartella o nella cache non viene riscaricata.",
    searchPh: "Cerca licenza", nLic: "{n} licenze", nLic1: "1 licenza", colLic: "Licenza", colImg: "Immagine", colState: "Stato",
    onPC: "Su questo computer", toDl: "Da scaricare · {s}", revoked: "Revocata", noLic: "Nessuna licenza ha un'immagine pronta. Creala dalla pagina della licenza su Citadel.",
    noMatch: "Nessuna licenza corrisponde.", dlFoot: "Scaricamento {p} · {d} di {t}", checkingImg: "Controllo dell'immagine…",
    locH: "Quale file installare?", locS: "Le immagini trovate in questa cartella e nella cache. Prima di scriverle l'installer controlla firma e integrità.",
    colFile: "File", ready: "Pronta", baseMissing: "Manca la base {r}", drop: "Trascina qui un file .lvsimg", or: "oppure", choose: "scegli un file",
    noLocal: "Nessuna immagine trovata qui. Trascinane una o sceglila dal disco.",
    modeH: "Cosa fare con i dati del tablet?", modeS: "Si può aggiornare un tablet già in uso senza perdere niente.",
    sumLic: "Licenza", sumImg: "Immagine", update: "Aggiorna", updateD: "Il tablet resta configurato: app, impostazioni e dati restano. Si sostituisce il sistema.",
    fresh: "Nuova installazione", freshD: "Il tablet torna come nuovo e si riattiva da solo con la licenza {l}. Per un tablet nuovo o da ripulire.", eraseAll: "Cancella tutti i dati",
    tabH: "Collega il tablet in modalità fastboot", tabS: "L'installer lo cerca da solo ogni secondo e controlla che sia il modello giusto.",
    how1: "Spegni il tablet.", how2: "Tieni premuti <b>Volume giù + Accensione</b> finché compare la schermata fastboot, poi rilascia.",
    how3: "Collegalo a questo computer con il cavo USB.", howHelp: "Non viene trovato? Apri {link}.", diagLink: "Impostazioni › Diagnostica",
    chkTablet: "Tablet", chkModel: "Modello", chkBoot: "Bootloader", chkParts: "Partizioni", unlocked: "sbloccato", locked: "bloccato",
    space: "spazio sufficiente", noSpace: "troppo piccole", lookingFor: "In attesa del tablet…", denied: "Il tablet c'è ma il sistema non permette di usarlo: vedi Diagnostica.",
    noFastboot: "Manca fastboot. Scaricalo da Impostazioni › Programma fastboot.",
    confNewH: "Nuova installazione su {s}", confUpdH: "Aggiornamento di {s}", confS: "Ultimo controllo prima di scrivere.",
    warnH: "Tutti i dati del tablet verranno cancellati", warnD: "App, file, account e impostazioni non si possono recuperare. Dopo il riavvio il tablet si riattiva con la licenza {l}.",
    typeTo: "Per continuare scrivi", eraseWord: "CANCELLA", eraseBtn: "Cancella e installa", installBtn: "Aggiorna il tablet",
    updNote: "App, impostazioni e dati del tablet restano. Si sostituisce il sistema: ci vogliono alcuni minuti.",
    wH: "Scrittura in corso", wS: "Non scollegare il cavo e non chiudere la finestra. Se qualcosa va storto si può riprovare da qui.",
    wFailH: "La scrittura non è riuscita", wStopH: "Scrittura interrotta", wFailS: "Il tablet è rimasto in modalità fastboot: ricollegalo se serve e riprova.",
    stop: "Interrompi", retry: "Riprova", about: "circa {t}", part: "{p} · parte {n} di {m}", checkFile: "controllo {f}",
    stCheck: "Controllo delle immagini", stDelta: "Modifiche della licenza {l}", stErase: "Cancellazione dei dati", stReboot: "Riavvio",
    wFoot: "{s} · licenza {l} · {m}", mNew: "nuova installazione", mUpd: "aggiornamento",
    stopQ: "Interrompere la scrittura?", stopD: "Il tablet resta in modalità fastboot con il sistema scritto a metà: non si avvia finché non ripeti l'installazione.",
    keepGoing: "Continua a scrivere",
    doneH: "Installazione completata", doneNewS: "Ora attiva il tablet con la licenza {l}.", doneActS: "Il tablet è attivo con la licenza {l}: è pronto.", doneUpdS: "Il tablet mantiene la sua attivazione: non serve fare altro.",
    rebooting: "Il tablet <b>{s}</b> si sta riavviando · durata {d}", actEyebrow: "Attivazione · licenza {l}",
    actHow: "Al primo avvio, dopo la connessione al Wi-Fi, inquadra questo QR con il tablet.", orType: "Oppure scrivi il codice",
    actOnce: "Il codice vale una sola attivazione. È lo stesso mostrato su Citadel.",
    actUsed: "La licenza {l} è già stata attivata, quindi il suo codice non vale più. Per attivare questo tablet serve un codice nuovo.",
    actNew: "Genera un nuovo codice di attivazione", actLocal: "Il QR e il codice di attivazione sono nella pagina della licenza {l} su Citadel.",
    actRevoked: "La licenza {l} è revocata: non riceve codici di attivazione.",
    actWaiting: "In attesa che il tablet usi la licenza…", actDone: "Tablet attivato", actDoneAt: "Licenza usata alle {t}",
    openCitadel: "Apri la licenza su Citadel", close: "Chiudi", another: "Installa un altro tablet",
    toSetup: "Installazione", sAccount: "Account Citadel", sSpace: "Spazio su disco", sDiag: "Diagnostica", sFastboot: "Programma fastboot",
    sHistory: "Registro", sLang: "Lingua", sInfo: "Informazioni",
    accS: "L'installer usa questo accesso per vedere le licenze, scaricare le immagini e mostrare il QR di attivazione.",
    accUser: "Utente", accCitadel: "Citadel", accLinked: "Collegato il", accUntil: "Valido fino al", accOut: "Esci da Citadel",
    accOutNote: "I file scaricati restano nella cache. L'accesso si può revocare anche da Citadel.", accNone: "Non sei collegato a nessuna Citadel.",
    accIn: "Accedi a Citadel", fromHere: "da questo computer",
    spS: "Le immagini scaricate restano in cache per non riscaricarle. Le immagini delle licenze sono piccole; le basi sono grandi.",
    inCache: "in cache", base: "Base {r}", unusedT: "non più usata", licImg: "Licenza {l} · immagine {b}", oldImg: "Licenza {l} · immagine {b} · superata",
    partial: "Scaricamenti interrotti", work: "File temporanei di lavoro", free: "Libera {s}", nothing: "Niente da liberare",
    cacheNote: "Svuotare la cache non rimuove le immagini da Citadel", workdir: "Cartella di lavoro", change: "Cambia",
    freeOf: "{f} liberi · ne servono circa {n}", emptyCache: "La cache è vuota.", freed: "Liberati {s}",
    diagS: "Controlla che questo computer possa scrivere un tablet. Se chiedi aiuto, allega il rapporto.",
    dFastboot: "fastboot", dUsb: "Permessi USB", dUsbD: "Su Linux serve una regola udev per usare il tablet senza essere amministratore.",
    dUsbOk: "il tablet si può usare", dUsbUnknown: "si vede solo con il tablet collegato in fastboot", dUsbDenied: "il tablet c'è ma questo utente non può usarlo: serve la regola udev",
    udevBtn: "Installa la regola", udevDone: "Regola installata: scollega e ricollega il tablet",
    dSpace: "Spazio libero", dSpaceD: "{f} nella cartella di lavoro", dCitadel: "Citadel", dCitadelD: "{h} · risponde in {ms} ms",
    dTablet: "Tablet in fastboot", dTabletNone: "nessuno collegato in questo momento", repeat: "Ripeti i controlli", copyReport: "Copia il rapporto",
    lastCheck: "Ultimo controllo alle {t}", srcDownloaded: "scaricato dall'installer", srcChosen: "scelto da te", srcBeside: "accanto all'installer", srcPath: "di sistema",
    fbS: "È il programma che scrive le partizioni del tablet.", fbDl: "Quello scaricato dall'installer",
    fbDlD: "platform-tools {v} di Google, provato con il TB-8505F. Si scarica una volta da dl.google.com.",
    fbDlBtn: "Scarica da Google", fbDlHave: "Scaricato", fbMine: "Un programma scelto da me", fbMineD: "Per esempio quello degli Android SDK platform-tools.",
    browse: "Sfoglia", fbNone: "Nessun fastboot scelto", fbNoPt: "Google non pubblica platform-tools per questo sistema: installa fastboot dai pacchetti e sceglilo qui.",
    fbUsing: "In uso: {p} · {v}", fbDownloading: "Scaricamento di platform-tools…",
    hH: "Registro delle installazioni", hS: "Le installazioni fatte da questo computer, con l'output completo di fastboot.",
    hDate: "Data", hTablet: "Tablet", hLic: "Licenza", hMode: "Modalità", hRes: "Esito", hDur: "Durata", hNew: "nuova", hUpd: "aggiornamento",
    hOk: "riuscita", hFail: "non riuscita", hStop: "interrotta", hNone: "Ancora nessuna installazione da questo computer.", hLog: "Log · {d} · {s}",
    langS: "La lingua dell'installer. Non cambia la lingua del tablet.", langAuto: "Automatica", langAutoD: "Lingua del sistema",
    infoS: "LVS Installer scrive LvOS sui tablet gestiti da LVS Citadel.", iVer: "Versione", iSys: "Sistema", iTab: "Tablet supportati",
    iGuide: "Guida all'installazione", iLic: "Licenze open source", iSrc: "Codice sorgente", iFonts: "Caratteri IBM Plex (SIL Open Font License 1.1)",
    min: "{m} min {s} s", sec: "{s} s", mins: "{m} min", errTitle: "Qualcosa non va",
  },
  en: {
    steps: ["Start", "Image", "Data", "Tablet", "Writing"], settings: "Settings", next: "Continue", back: "Back",
    stepOf: "Step {n} of 5", notLinked: "Not connected to Citadel", recommended: "Recommended",
    startH: "How do you want to install?", startS: "You can change your mind at any time by coming back to this step.",
    optCitadel: "Sign in to Citadel", optCitadelD: "See Citadel's licenses, download the right image and get the device's activation QR at the end. Everything is handled for you.",
    optLocal: "Use an .lvsimg file", optLocalD: "To install without a network: pick an image already downloaded, on this computer or on a USB stick. You still need a license to activate the device.",
    signH: "Sign in to Citadel", signS: "Open the address, sign in with your account, type the code and allow access.",
    reachable: "reachable", checking: "checking…", addrPh: "citadel.example.org", editAddr: "Change address",
    openOn: "Open on a phone or a computer", clickHint: "Click the address: it opens in the default browser with the code filled in",
    waiting: "Waiting for approval · the code expires in {t}", expired: "The code expired.", newCode: "New code",
    signFoot: "The sign-in lasts 30 days · revoke it in Citadel, Account › Connected installers", copyCode: "Copy the code",
    copyLink: "Copy the address", copied: "Copied", askAddr: "Type Citadel's address and press Enter.",
    imgH: "Which image do you want to install?", imgS: "The licenses of {inst}. An image already in this folder or in the cache is not downloaded again.",
    searchPh: "Search license", nLic: "{n} licenses", nLic1: "1 license", colLic: "License", colImg: "Image", colState: "Status",
    onPC: "On this computer", toDl: "To download · {s}", revoked: "Revoked", noLic: "No license has a finished image. Build one from the license page on Citadel.",
    noMatch: "No license matches.", dlFoot: "Downloading {p} · {d} of {t}", checkingImg: "Checking the image…",
    locH: "Which file do you want to install?", locS: "The images found in this folder and in the cache. The installer checks their signature and integrity before writing.",
    colFile: "File", ready: "Ready", baseMissing: "Base {r} missing", drop: "Drop an .lvsimg file here", or: "or", choose: "choose a file",
    noLocal: "No image found here. Drop one or pick it from disk.",
    modeH: "What about the tablet's data?", modeS: "A tablet in use can be updated without losing anything.",
    sumLic: "License", sumImg: "Image", update: "Update", updateD: "The tablet stays set up: apps, settings and data stay. The system is replaced.",
    fresh: "New install", freshD: "The tablet goes back to new and activates itself with license {l}. For a new tablet or one to wipe.", eraseAll: "Erases all data",
    tabH: "Connect the tablet in fastboot mode", tabS: "The installer looks for it every second and checks it is the right model.",
    how1: "Turn the tablet off.", how2: "Hold <b>Volume down + Power</b> until the fastboot screen appears, then let go.",
    how3: "Connect it to this computer with the USB cable.", howHelp: "Not found? Open {link}.", diagLink: "Settings › Diagnostics",
    chkTablet: "Tablet", chkModel: "Model", chkBoot: "Bootloader", chkParts: "Partitions", unlocked: "unlocked", locked: "locked",
    space: "large enough", noSpace: "too small", lookingFor: "Waiting for the tablet…", denied: "The tablet is there but the system does not allow using it: see Diagnostics.",
    noFastboot: "fastboot is missing. Download it from Settings › fastboot program.",
    confNewH: "New install on {s}", confUpdH: "Update of {s}", confS: "Last check before writing.",
    warnH: "All data on the tablet will be erased", warnD: "Apps, files, accounts and settings cannot be recovered. After the restart the tablet activates itself with license {l}.",
    typeTo: "To continue type", eraseWord: "ERASE", eraseBtn: "Erase and install", installBtn: "Update the tablet",
    updNote: "The tablet's apps, settings and data stay. The system is replaced: it takes a few minutes.",
    wH: "Writing", wS: "Do not unplug the cable or close the window. If something goes wrong you can try again from here.",
    wFailH: "Writing failed", wStopH: "Writing stopped", wFailS: "The tablet is still in fastboot mode: reconnect it if needed and try again.",
    stop: "Stop", retry: "Try again", about: "about {t}", part: "{p} · part {n} of {m}", checkFile: "checking {f}",
    stCheck: "Checking the images", stDelta: "License {l} changes", stErase: "Erasing data", stReboot: "Restart",
    wFoot: "{s} · license {l} · {m}", mNew: "new install", mUpd: "update",
    stopQ: "Stop writing?", stopD: "The tablet stays in fastboot mode with a half-written system: it does not start until you install again.",
    keepGoing: "Keep writing",
    doneH: "Installation complete", doneNewS: "Now activate the tablet with license {l}.", doneActS: "The tablet is active with license {l}: it is ready.", doneUpdS: "The tablet keeps its activation: nothing else to do.",
    rebooting: "Tablet <b>{s}</b> is restarting · took {d}", actEyebrow: "Activation · license {l}",
    actHow: "At first start, after connecting to Wi-Fi, scan this QR with the tablet.", orType: "Or type the code",
    actOnce: "The code works for one activation. It is the same shown on Citadel.",
    actUsed: "License {l} has already been activated, so its code is no longer valid. This tablet needs a new code.",
    actNew: "Create a new activation code", actLocal: "The activation QR and code are on license {l}'s page in Citadel.",
    actRevoked: "License {l} is revoked: it gets no activation codes.",
    actWaiting: "Waiting for the tablet to use the license…", actDone: "Tablet activated", actDoneAt: "License used at {t}",
    openCitadel: "Open the license in Citadel", close: "Close", another: "Install another tablet",
    toSetup: "Installation", sAccount: "Citadel account", sSpace: "Disk space", sDiag: "Diagnostics", sFastboot: "fastboot program",
    sHistory: "History", sLang: "Language", sInfo: "About",
    accS: "The installer uses this sign-in to see the licenses, download images and show the activation QR.",
    accUser: "User", accCitadel: "Citadel", accLinked: "Connected on", accUntil: "Valid until", accOut: "Sign out of Citadel",
    accOutNote: "Downloaded files stay in the cache. The sign-in can also be revoked from Citadel.", accNone: "You are not connected to any Citadel.",
    accIn: "Sign in to Citadel", fromHere: "from this computer",
    spS: "Downloaded images stay in the cache so they are not downloaded again. License images are small; bases are large.",
    inCache: "in cache", base: "Base {r}", unusedT: "no longer used", licImg: "License {l} · image {b}", oldImg: "License {l} · image {b} · superseded",
    partial: "Interrupted downloads", work: "Temporary work files", free: "Free {s}", nothing: "Nothing to free",
    cacheNote: "Clearing the cache does not remove images from Citadel", workdir: "Work folder", change: "Change",
    freeOf: "{f} free · about {n} needed", emptyCache: "The cache is empty.", freed: "Freed {s}",
    diagS: "Checks that this computer can write a tablet. If you ask for help, attach the report.",
    dFastboot: "fastboot", dUsb: "USB permissions", dUsbD: "On Linux a udev rule is needed to use the tablet without being administrator.",
    dUsbOk: "the tablet can be used", dUsbUnknown: "visible only with the tablet connected in fastboot", dUsbDenied: "the tablet is there but this user may not use it: the udev rule is needed",
    udevBtn: "Install the rule", udevDone: "Rule installed: unplug the tablet and plug it in again",
    dSpace: "Free space", dSpaceD: "{f} in the work folder", dCitadel: "Citadel", dCitadelD: "{h} · answers in {ms} ms",
    dTablet: "Tablet in fastboot", dTabletNone: "none connected right now", repeat: "Check again", copyReport: "Copy the report",
    lastCheck: "Last check at {t}", srcDownloaded: "downloaded by the installer", srcChosen: "chosen by you", srcBeside: "next to the installer", srcPath: "system",
    fbS: "The program that writes the tablet's partitions.", fbDl: "The one the installer downloads",
    fbDlD: "Google's platform-tools {v}, tested with the TB-8505F. Downloaded once from dl.google.com.",
    fbDlBtn: "Download from Google", fbDlHave: "Downloaded", fbMine: "A program I choose", fbMineD: "For example the Android SDK platform-tools one.",
    browse: "Browse", fbNone: "No fastboot chosen", fbNoPt: "Google publishes no platform-tools for this system: install fastboot from your packages and choose it here.",
    fbUsing: "In use: {p} · {v}", fbDownloading: "Downloading platform-tools…",
    hH: "Installation history", hS: "The installations made from this computer, with fastboot's full output.",
    hDate: "Date", hTablet: "Tablet", hLic: "License", hMode: "Mode", hRes: "Result", hDur: "Duration", hNew: "new", hUpd: "update",
    hOk: "succeeded", hFail: "failed", hStop: "stopped", hNone: "No installations from this computer yet.", hLog: "Log · {d} · {s}",
    langS: "The installer's language. It does not change the tablet's language.", langAuto: "Automatic", langAutoD: "System language",
    infoS: "LVS Installer writes LvOS onto the tablets managed by LVS Citadel.", iVer: "Version", iSys: "System", iTab: "Supported tablets",
    iGuide: "Installation guide", iLic: "Open-source licenses", iSrc: "Source code", iFonts: "IBM Plex fonts (SIL Open Font License 1.1)",
    min: "{m} min {s} s", sec: "{s} s", mins: "{m} min", errTitle: "Something is wrong",
  },
};
let LANG = "it";
function t(k, v = {}) {
  const s = (T[LANG] && T[LANG][k]) ?? T.it[k] ?? k;
  return typeof s === "string" ? s.replace(/\{(\w+)\}/g, (_, x) => (v[x] ?? "")) : s;
}
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const NB = " "; // numbers never part from their unit

function size(b) {
  const u = ["B", "KB", "MB", "GB", "TB"];
  let i = 0, n = Number(b) || 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  const s = i === 0 ? String(n) : n.toLocaleString(LANG === "it" ? "it-IT" : "en-GB", { maximumFractionDigits: n < 10 ? 1 : 0 });
  return s + NB + u[i];
}
function dur(sec) {
  sec = Math.max(0, Math.round(sec));
  const m = Math.floor(sec / 60), s = sec % 60;
  return m ? t("min", { m, s }).replace(/ (?=min|s\b)/g, NB) : t("sec", { s }).replace(" ", NB);
}
function eta(sec) { const m = Math.max(1, Math.round(sec / 60)); return sec < 60 ? t("sec", { s: Math.max(5, Math.round(sec / 5) * 5) }) : t("mins", { m }); }
function when(unix, withYear) {
  const d = new Date(unix * 1000);
  const o = withYear ? { day: "numeric", month: "long", year: "numeric", hour: "2-digit", minute: "2-digit" } : { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" };
  return d.toLocaleString(LANG === "it" ? "it-IT" : "en-GB", o);
}
function day(unix) { return new Date(unix * 1000).toLocaleDateString(LANG === "it" ? "it-IT" : "en-GB", { day: "numeric", month: "long", year: "numeric" }); }

// ---------------------------------------------------------------- state
const S = {
  info: null, screen: "start", path: "citadel",
  sign: { addr: "", editing: false, check: null, checking: false, link: null, expires: 0, error: "", busy: false },
  list: null, loading: false, query: "", picked: "", prep: { busy: false, label: "", done: 0, total: 0 },
  summary: null, mode: "update", tablet: null, tabletErr: "", confirm: "",
  w: null, done: null, act: null, actBusy: false, error: "",
  set: { section: "account", from: "start", cache: null, sel: {}, diag: null, diagAt: 0, fb: null, hist: null, rec: null, busy: "" },
};

function stepIndex() {
  return { start: 0, signin: 0, images: 1, local: 1, mode: 2, tablet: 3, confirm: 4, write: 4, done: 5 }[S.screen] ?? 0;
}

// ---------------------------------------------------------------- shell
const $ = (sel) => document.querySelector(sel);
function header() {
  const settings = S.screen === "settings";
  let mid = `<span class="top-title">${t("settings")}</span>`;
  if (!settings) {
    const cur = stepIndex();
    mid = `<nav class="steps" aria-label="${t("settings") === "Impostazioni" ? "Passaggi" : "Steps"}">` + t("steps").map((s, i) => {
      if (i < cur) return `<span class="s done">${ic("check", 13, "var(--ok)", 2.4)}${s}</span>`;
      if (i === cur) return `<span class="s cur" aria-current="step">${s}</span>`;
      return `<span class="s">${s}</span>`;
    }).join(`<span class="sep">${ic("chev", 12, "#3a3a41", 2)}</span>`) + `</nav>`;
  }
  $("#top-mid").innerHTML = mid;
  const s = S.info && S.info.session;
  const chip = s
    ? `<button class="chip" data-act="open-account" title="${esc(s.host)}"><span class="dot"></span>${esc(s.user)}<span class="inst">${esc(s.instance)}</span></button>`
    : `<span class="chip mute"><span class="dot off"></span>${t("notLinked")}</span>`;
  $("#top-right").innerHTML = chip + `<button class="iconbtn${settings ? " on" : ""}" data-act="gear" aria-label="${t("settings")}" title="${t("settings")}">${ic("gear", 17)}</button>`;
}

function frame({ h1, sub, body, left = "", right = "", fill = false }) {
  return `<section class="screen"><main class="main${fill ? " fill" : ""}">
    <div><h1>${h1}</h1>${sub ? `<p class="sub">${sub}</p>` : ""}</div>
    ${S.error ? errBox(S.error) : ""}
    ${body}</main>
    <footer class="foot"><div class="foot-left" id="foot-left">${left}</div><div class="foot-right">${right}</div></footer></section>`;
}
const errBox = (msg) => errBox2(String(msg).replace(/^Error: /, ""));
const errBox2 = (msg) => `<div class="err" role="alert">${ic("warn", 18, "var(--redtxt)", 2)}<div><b>${t("errTitle")}</b><br><span class="sel">${esc(msg)}</span></div></div>`;
const backBtn = (act = "back") => `<button class="ghost" data-act="${act}">${ic("back", 15)}${t("back")}</button>`;
const nextBtn = (enabled, act = "next", label = t("next"), busy = false) =>
  `<button class="btn" data-act="${act}" ${enabled && !busy ? "" : "disabled"}>${busy ? '<span class="spin"></span>' : ""}${label}</button>`;
const radio = (on) => `<span class="radio${on ? " on" : ""}"></span>`;

function render() {
  document.documentElement.lang = LANG;
  header();
  const fn = SCREENS[S.screen] || SCREENS.start;
  $("#body").innerHTML = fn();
  after[S.screen] && after[S.screen]();
}
const after = {};

function toast(msg) {
  const el = $("#toast");
  el.textContent = msg;
  el.classList.add("show");
  clearTimeout(toast.t);
  toast.t = setTimeout(() => el.classList.remove("show"), 1600);
}
function dialog({ title, text, ok, cancel, danger }) {
  return new Promise((resolve) => {
    const d = $("#dialog");
    d.innerHTML = `<div class="dialog" role="dialog" aria-modal="true" aria-labelledby="dlg-t"><h2 id="dlg-t">${title}</h2><p>${text}</p>
      <div class="acts"><button class="btn2" data-r="0">${cancel}</button><button class="btn${danger ? "" : ""}" data-r="1">${ok}</button></div></div>`;
    d.hidden = false;
    const done = (v) => { d.hidden = true; d.innerHTML = ""; document.removeEventListener("keydown", key); resolve(v); };
    const key = (e) => { if (e.key === "Escape") done(false); };
    document.addEventListener("keydown", key);
    d.onclick = (e) => { const b = e.target.closest("[data-r]"); if (b) done(b.dataset.r === "1"); else if (e.target === d) done(false); };
    d.querySelector('[data-r="0"]').focus();
  });
}
async function copy(text) { try { await App().CopyText(text); toast(t("copied")); } catch (e) { toast(String(e)); } }
async function refreshInfo() {
  S.info = await App().Info();
  const p = S.info.prefs.lang || (S.info.system_lang === "it" ? "it" : S.info.system_lang ? "en" : "it");
  LANG = T[p] ? p : "it";
}
function show(screen) { S.error = ""; S.screen = screen; render(); }
function fail(e) { S.error = String(e && e.message ? e.message : e); render(); }

// ---------------------------------------------------------------- 1 start
const SCREENS = {};
SCREENS.start = () => frame({
  h1: t("startH"), sub: t("startS"),
  body: `<div class="opts">
    ${opt(S.path === "citadel", "path:citadel", "monitor", t("optCitadel"), t("optCitadelD"), `<span class="tag ok-t">${t("recommended")}</span>`)}
    ${opt(S.path === "local", "path:local", "file", t("optLocal"), t("optLocalD"))}</div>`,
  left: t("stepOf", { n: 1 }), right: nextBtn(true, "start-next"),
});
function opt(on, act, icon, title, desc, right = "") {
  return `<button class="opt${on ? " on" : ""}" data-act="${act}" role="radio" aria-checked="${on}">${radio(on)}
    ${icon ? `<span class="ico">${ic(icon, 18)}</span>` : ""}<div style="flex:1;min-width:0"><div class="t">${title}</div>${desc ? `<div class="d">${desc}</div>` : ""}</div>${right}</button>`;
}

// ---------------------------------------------------------------- 1a sign-in
SCREENS.signin = () => {
  const g = S.sign;
  let addr;
  if (g.editing || !g.addr) {
    addr = `<div class="addr">${t("accCitadel")} <input id="addr" value="${esc(g.addr)}" placeholder="${t("addrPh")}" spellcheck="false" autocomplete="off" aria-label="${t("accCitadel")}"></div>`;
  } else {
    const st = g.checking ? `<span class="dim">· ${t("checking")}</span>` : g.check ? `<span class="ok-t">· ${t("reachable")}</span>` : "";
    addr = `<div class="addr">${t("accCitadel")} <span class="host sel">${esc(hostOf(g.addr))}</span>
      <button class="iconbtn" data-act="edit-addr" aria-label="${t("editAddr")}" title="${t("editAddr")}" style="width:24px;height:24px">${ic("pencil", 14)}</button>${st}</div>`;
  }
  let center = "";
  if (g.link) {
    const code = g.link.user_code;
    const cells = [...code].map((c, i) => c === "-" ? `<span class="dash"></span>` : `<span class="c" style="animation-delay:${i * 30}ms">${esc(c)}</span>`).join("");
    const left = Math.max(0, g.expires - Date.now() / 1000);
    center = `<div class="center" style="margin-top:6px">
      <div class="code" aria-label="${esc(code)}">${cells}<button class="iconbtn" data-act="copy-code" aria-label="${t("copyCode")}" title="${t("copyCode")}" style="margin-left:8px;width:40px;height:40px;border:1px solid var(--line)">${ic("copy", 16)}</button></div>
      <div class="mute" style="font-size:15px;margin-top:10px">${t("openOn")}</div>
      <div class="linkpill"><button class="u" data-act="open-link">${esc(hostOf(g.link.verification_uri))}${ic("ext", 15)}</button><button class="cp" data-act="copy-link" aria-label="${t("copyLink")}" title="${t("copyLink")}">${ic("copy", 16)}</button></div>
      <span class="dim" style="font-size:13px">${t("clickHint")}</span>
      ${left > 0 ? `<div class="waiting"><span class="spin"></span><span id="countdown">${t("waiting", { t: mmss(left) })}</span></div>`
        : `<div class="waiting">${t("expired")} <button class="btn2 sm" data-act="new-code">${t("newCode")}</button></div>`}</div>`;
  } else if (g.busy) {
    center = `<div class="center"><span class="spin"></span></div>`;
  } else if (!g.error) {
    center = `<p class="note">${t("askAddr")}</p>`;
  }
  return frame({
    h1: t("signH"), sub: t("signS"),
    body: addr + (g.error ? errBox(g.error) : "") + center,
    left: t("signFoot"), right: backBtn("sign-back"),
  });
};
after.signin = () => {
  const i = $("#addr");
  if (i) { i.focus(); i.select(); }
};
const hostOf = (u) => String(u || "").replace(/^https?:\/\//, "").replace(/\/$/, "");
const mmss = (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
async function startSignIn() {
  const g = S.sign;
  g.error = ""; g.link = null; g.busy = true; g.editing = false; g.check = null; g.checking = true;
  render();
  try {
    g.check = await App().CheckCitadel(g.addr);
    g.addr = g.check.url;
    g.checking = false;
    try { localStorage.setItem("citadel", g.addr); } catch (_) { /* storage is optional */ }
    g.link = await App().SignIn(g.addr);
    g.expires = Date.now() / 1000 + g.link.expires_in;
  } catch (e) {
    g.error = String(e);
    g.checking = false;
  }
  g.busy = false;
  render();
}
setInterval(() => {
  if (S.screen !== "signin" || !S.sign.link) return;
  const left = S.sign.expires - Date.now() / 1000;
  const el = $("#countdown");
  if (left <= 0) render();
  else if (el) el.textContent = t("waiting", { t: mmss(left) });
}, 1000);

// ---------------------------------------------------------------- 2 images
function imgText(r) {
  const parts = [String(r.image), "LvOS" + NB + r.release];
  if (r.sentinel) parts.push("Sentinel" + NB + r.sentinel);
  return parts.join(" · ");
}
function filtered() {
  const q = S.query.trim().toLowerCase();
  const rows = (S.list && S.list.rows) || [];
  return q ? rows.filter((r) => (r.license + " " + (r.label || "")).toLowerCase().includes(q)) : rows;
}
SCREENS.images = () => {
  const rows = filtered();
  const inst = (S.info.session && S.info.session.instance) || "Citadel";
  const all = (S.list && S.list.rows.length) || 0;
  let table;
  if (S.loading) table = `<div class="box"><div class="empty"><span class="spin"></span></div></div>`;
  else if (!all) table = `<div class="box"><div class="empty">${t("noLic")}</div></div>`;
  else if (!rows.length) table = `<div class="box"><div class="empty">${t("noMatch")}</div></div>`;
  else table = `<div class="box"><table class="t"><thead><tr><th style="width:16px"></th><th style="padding-left:0">${t("colLic")}</th><th>${t("colImg")}</th><th style="text-align:right">${t("colState")}</th></tr></thead><tbody>
    ${rows.map((r) => {
      const on = S.picked === r.license;
      const st = r.revoked ? `<span class="status"><span class="dot warn"></span>${t("revoked")}</span>`
        : r.local ? `<span class="status"><span class="dot"></span>${t("onPC")}</span>`
        : `<span class="status"><span class="dot blue"></span>${t("toDl", { s: size(r.download) })}</span>`;
      const bar = on && S.prep.busy && S.prep.total ? `<div class="rowbar"><i id="rowbar" style="width:${(100 * S.prep.done / S.prep.total).toFixed(1)}%"></i></div>` : "";
      return `<tr class="${on ? "on" : ""}${r.revoked ? " off" : ""}" data-act="${r.revoked ? "" : "pick"}" data-l="${esc(r.license)}">
        <td style="width:16px">${radio(on)}</td>
        <td style="padding-left:0"><span class="num">${esc(r.license)}</span><b style="font-weight:500">${esc(r.label || "")}</b></td>
        <td class="mute" style="font-size:13px">${imgText(r)}${bar}</td><td style="text-align:right">${st}</td></tr>`;
    }).join("")}</tbody></table></div>`;
  const n = all === 1 ? t("nLic1") : t("nLic", { n: all });
  return frame({
    h1: t("imgH"), sub: t("imgS", { inst: esc(inst) }),
    body: (S.list && S.list.note ? `<div class="err">${ic("warn", 18, "var(--redtxt)", 2)}<span class="sel">${esc(S.list.note)}</span></div>` : "") +
      `<div style="display:flex;align-items:center;justify-content:space-between;gap:12px">
        <label class="search">${ic("search", 15)}<input id="q" value="${esc(S.query)}" placeholder="${t("searchPh")}" aria-label="${t("searchPh")}" spellcheck="false"></label>
        <span class="dim" style="font-size:13px">${all ? n : ""}</span></div>` + table,
    left: prepLeft(t("stepOf", { n: 2 })), right: backBtn() + nextBtn(!!S.picked, "prepare", t("next"), S.prep.busy),
  });
};
function prepLeft(dflt) {
  if (!S.prep.busy) return dflt;
  if (S.prep.total) {
    const pct = Math.round(100 * S.prep.done / S.prep.total) + NB + "%";
    return t("dlFoot", { p: pct, d: size(S.prep.done), t: size(S.prep.total) });
  }
  return t("checkingImg");
}
async function loadList(fromCitadel) {
  S.loading = true; render();
  try { S.list = await App().Images(fromCitadel); S.list.rows = S.list.rows || []; } catch (e) { S.list = { rows: [], note: String(e) }; }
  S.loading = false;
  const usable = S.list.rows.filter((r) => !r.revoked && (fromCitadel || r.local));
  if (!S.list.rows.some((r) => r.license === S.picked)) S.picked = usable.length === 1 ? usable[0].license : "";
  render();
}
async function prepare() {
  if (!S.picked || S.prep.busy) return;
  S.prep = { busy: true, label: "", done: 0, total: 0 };
  S.error = "";
  render();
  try {
    S.summary = await App().Prepare(S.picked, S.screen === "images");
    S.prep.busy = false;
    S.mode = "update";
    show("mode");
  } catch (e) {
    S.prep.busy = false;
    fail(e);
  }
}

// ---------------------------------------------------------------- 2b local
SCREENS.local = () => {
  const rows = (S.list && S.list.rows) || [];
  let table = "";
  if (S.loading) table = `<div class="box"><div class="empty"><span class="spin"></span></div></div>`;
  else if (rows.length) table = `<div class="box"><table class="t"><thead><tr><th style="width:16px"></th><th style="padding-left:0">${t("colFile")}</th><th>${t("colImg")}</th><th style="text-align:right">${t("colState")}</th></tr></thead><tbody>
    ${rows.map((r) => {
      const on = S.picked === r.license;
      const st = r.local ? `<span class="status"><span class="dot"></span>${t("ready")}</span>` : `<span class="status"><span class="dot warn"></span>${t("baseMissing", { r: esc(r.release) })}</span>`;
      return `<tr class="${on ? "on" : ""}${r.local ? "" : " off"}" data-act="${r.local ? "pick" : ""}" data-l="${esc(r.license)}">
        <td style="width:16px">${radio(on)}</td>
        <td style="padding-left:0"><span class="num">${esc(r.license)}</span><span class="mono" style="font-size:13px">${esc(r.file)}</span></td>
        <td class="mute" style="font-size:13px">${imgText(r)} · ${esc(shortDir(r.dir))}</td><td style="text-align:right">${st}</td></tr>`;
    }).join("")}</tbody></table></div>`;
  return frame({
    h1: t("locH"), sub: t("locS"), fill: true,
    body: table + (!S.loading && !rows.length ? `<p class="note">${t("noLocal")}</p>` : "") +
      `<button class="drop" id="drop" data-act="choose-file">${ic("upload", 26)}<span>${t("drop")}</span><span style="font-size:13px">${t("or")} <span style="color:var(--text);text-decoration:underline;text-underline-offset:3px">${t("choose")}</span></span></button>`,
    left: prepLeft(t("stepOf", { n: 2 })), right: backBtn() + nextBtn(!!S.picked, "prepare", t("next"), S.prep.busy),
  });
};
function shortDir(d) {
  const home = S.set.cache && S.set.cache.home;
  if (home && d.startsWith(home)) return "~" + d.slice(home.length);
  return d;
}
async function addFiles(paths) {
  try {
    await App().AddFiles(paths);
    S.path = "local";
    if (S.screen !== "local") S.screen = "local";
    await loadList(false);
    const r = S.list.rows.find((x) => paths.some((p) => p === x.device) && x.local);
    if (r) { S.picked = r.license; render(); }
  } catch (e) { fail(e); }
}

// ---------------------------------------------------------------- 3 mode
function sumLine() {
  const r = S.summary.row;
  return `<div class="sum"><span>${t("sumLic")} <b class="mono">${esc(r.license)}</b> <b>${esc(r.label || "")}</b></span>
    <span>${t("sumImg")} <b>${r.image}</b></span><span>LvOS <b>${esc(r.release)}</b></span>${r.sentinel ? `<span>Sentinel <b>${esc(r.sentinel)}</b></span>` : ""}</div>`;
}
SCREENS.mode = () => frame({
  h1: t("modeH"), sub: t("modeS"),
  body: sumLine() + `<div class="opts">
    ${opt(S.mode === "update", "mode:update", "", t("update"), t("updateD"), `<span class="tag ok-t">${t("recommended")}</span>`)}
    ${opt(S.mode === "new", "mode:new", "", t("fresh"), t("freshD", { l: esc(S.summary.row.license) }), `<span class="tag red-t">${t("eraseAll")}</span>`)}</div>`,
  left: t("stepOf", { n: 3 }), right: backBtn() + nextBtn(true, "to-tablet"),
});

// ---------------------------------------------------------------- 4 tablet
const TABLET_SVG = `<svg width="210" height="230" viewBox="0 0 210 230" role="img" aria-label="Volume giù + Power">
<rect x="8" y="12" width="122" height="199" rx="10" fill="#18181c" stroke="#3a3a41" stroke-width="2"/>
<rect x="15" y="22" width="108" height="179" rx="3" fill="#0e0e10"/>
<text x="69" y="115" fill="#6c6c75" font-family="IBM Plex Mono, monospace" font-size="10" text-anchor="middle">FASTBOOT</text>
<rect x="130" y="34" width="4" height="26" rx="1.5" fill="#4a4a52"/><rect x="130" y="61" width="4" height="26" rx="1.5" fill="#d92b22"/>
<rect x="130" y="112" width="4" height="14" rx="1.5" fill="#d92b22"/>
<text x="140" y="51" fill="#6c6c75" font-family="IBM Plex Sans, sans-serif" font-size="11">Vol +</text>
<text x="140" y="78" fill="#ececef" font-family="IBM Plex Sans, sans-serif" font-size="11">Vol −</text>
<text x="140" y="123" fill="#ececef" font-family="IBM Plex Sans, sans-serif" font-size="11">Power</text></svg>`;
function checkRow(state, k, v) {
  const icon = state === "ok" ? ic("check", 15, "var(--ok)", 2.4) : state === "bad" ? ic("x", 15, "var(--redtxt)", 2.4) : `<span class="dot off"></span>`;
  return `<div class="r"><span class="i">${icon}</span><span class="k">${k}</span><span class="${state === "bad" ? "red-t" : ""}">${v}</span></div>`;
}
function tabletChecks() {
  const c = S.tablet;
  if (S.tabletErr) return `<div class="err">${ic("warn", 18, "var(--redtxt)", 2)}<span>${esc(S.tabletErr)}</span></div>`;
  if (!c || !c.serial) {
    const msg = c && c.denied ? t("denied") : c && c.problem ? esc(c.problem) : t("lookingFor");
    return `<div class="box checks"><div class="r"><span class="waiting"><span class="spin"></span>${msg}</span></div></div>`;
  }
  const model = c.model_ok ? "ok" : c.product ? "bad" : "";
  const unl = !c.model_ok ? "" : c.unlocked_ok ? "ok" : "bad";
  const sz = !c.unlocked_ok ? "" : c.sizes_ok ? "ok" : "bad";
  return `<div class="box checks">${checkRow("ok", t("chkTablet"), `<span class="mono">${esc(c.serial)}</span>`)}
    ${checkRow(model, t("chkModel"), esc(c.product === "akita_row_wifi" ? "TB-8505F" : c.product || "—"))}
    ${checkRow(unl, t("chkBoot"), unl === "" ? "—" : c.unlocked_ok ? t("unlocked") : t("locked"))}
    ${checkRow(sz, t("chkParts"), sz === "" ? "—" : c.sizes_ok ? t("space") : t("noSpace"))}</div>
    ${c.problem ? `<p class="note red-t sel" style="margin:10px 0 0">${esc(c.problem)}</p>` : ""}`;
}
SCREENS.tablet = () => frame({
  h1: t("tabH"), sub: t("tabS"),
  body: `<div class="tab-grid">${TABLET_SVG}
    <ol class="how"><li><span class="n">01</span>${t("how1")}</li><li><span class="n">02</span><span>${t("how2")}</span></li>
      <li><span class="n">03</span>${t("how3")}</li>
      <li style="font-size:13px;color:var(--mute)"><span class="n" style="visibility:hidden">00</span><span>${t("howHelp", { link: `<button class="link" data-act="open-diag">${t("diagLink")}</button>` })}</span></li></ol>
    <div id="checks">${tabletChecks()}</div></div>`,
  left: t("stepOf", { n: 4 }), right: backBtn() + `<span id="tab-next">${nextBtn(S.tablet && S.tablet.ready, "to-confirm")}</span>`,
});
async function startWatch() {
  S.tablet = null; S.tabletErr = "";
  try { await App().WatchTablet(); } catch (e) { S.tabletErr = String(e).includes("fastboot not found") ? t("noFastboot") : String(e); render(); }
}
function patchTablet() {
  if (S.screen !== "tablet") return;
  const el = $("#checks"); if (el) el.innerHTML = tabletChecks();
  const n = $("#tab-next"); if (n) n.innerHTML = nextBtn(S.tablet && S.tablet.ready, "to-confirm");
}

// ---------------------------------------------------------------- 5 confirm
SCREENS.confirm = () => {
  const r = S.summary.row, serial = esc(S.tablet.serial);
  if (S.mode === "update") {
    return frame({
      h1: t("confUpdH", { s: serial }), sub: t("confS"),
      body: sumLine() + `<p class="note" style="font-size:14px">${t("updNote")}</p>`,
      left: t("stepOf", { n: 5 }), right: backBtn() + nextBtn(true, "write", t("installBtn")),
    });
  }
  const word = t("eraseWord"), good = S.confirm.trim().toUpperCase() === word;
  return frame({
    h1: t("confNewH", { s: serial }), sub: t("confS"),
    body: sumLine() + `<div class="err">${ic("warn", 20, "var(--redtxt)", 2)}<div><b style="font-size:15px">${t("warnH")}</b><br>${t("warnD", { l: esc(r.license) })}</div></div>
      <div class="typebox" style="margin-top:14px"><label for="conf">${t("typeTo")} <span class="mono red-t" style="letter-spacing:.08em">${word}</span></label>
      <input id="conf" value="${esc(S.confirm)}" autocomplete="off" spellcheck="false" class="${good ? "good" : ""}"></div>`,
    left: t("stepOf", { n: 5 }), right: backBtn() + `<span id="conf-btn">${nextBtn(good, "write", t("eraseBtn"))}</span>`,
  });
};
after.confirm = () => { const i = $("#conf"); if (i) { i.focus(); i.setSelectionRange(i.value.length, i.value.length); } };

// ---------------------------------------------------------------- 6 writing
function stepLabel(k) {
  if (k === "check") return t("stCheck");
  if (k === "delta") return t("stDelta", { l: S.summary.row.license });
  if (k === "erase") return t("stErase");
  if (k === "reboot") return t("stReboot");
  return k.replace(/^flash:/, "");
}
function newWrite() {
  const steps = S.mode === "new" ? S.summary.steps_new : S.summary.steps_update;
  const wt = S.summary.weights || {};
  return { steps, weights: steps.map((k) => wt[k] || 1), cur: -1, prog: null, shown: steps.map(() => 0), times: {},
    stepStart: 0, start: Date.now(), sub: "", log: [], result: null, error: "", flashBytes: 0, flashSecs: 0 };
}
// how far the current step is, 0..1. Sparse writes report chunk n of m (about 64 MB each): between
// two reports the ring moves on with the time the chunks have taken so far. Steps that report
// nothing (small images, erasing, restarting) follow the expected time at the speed measured.
const FIXED_SECS = { erase: 4, reboot: 3 };
function stepFrac(i) {
  const w = S.w;
  if (w.result === "ok" || i < w.cur) return 1;
  if (i > w.cur || w.cur < 0) return 0;
  const now = Date.now(), k = w.steps[i], p = w.prog;
  let f;
  if (p && p.total) {
    if (p.chunks) {
      const per = p.done > 0 ? (p.at - w.stepStart) / p.done : expectedSecs(i) * 1000 / p.total;
      f = (p.done + Math.min(0.95, (now - p.at) / Math.max(per, 1))) / p.total;
    } else f = p.done / p.total;
  } else {
    const exp = (FIXED_SECS[k] || expectedSecs(i)) * 1000;
    f = 1 - Math.exp(-1.6 * (now - w.stepStart) / exp);       // ~80 % at the expected time
  }
  f = Math.min(w.result ? f : 0.97, Math.max(0, f));
  w.shown[i] = Math.max(w.shown[i], f);                         // never goes back
  return w.shown[i];
}
function expectedSecs(i) {
  const w = S.w, rate = w.flashSecs > 2 ? w.flashBytes / w.flashSecs : 25e6;   // bytes per second
  return Math.max(1.5, w.weights[i] / rate);
}
function overall() {
  const w = S.w; if (!w) return 0;
  if (w.result === "ok") return 1;
  const tot = w.weights.reduce((a, b) => a + b, 0);
  let d = 0;
  for (let i = 0; i < w.cur; i++) d += w.weights[i];
  if (w.cur >= 0 && w.cur < w.steps.length) d += w.weights[w.cur] * stepFrac(w.cur);
  return Math.min(1, d / tot);
}
const RING_C = 2 * Math.PI * 6.5;
const ring = (f, id = "") => `<svg class="ring"${id ? ` id="${id}"` : ""} width="16" height="16" viewBox="0 0 16 16" aria-hidden="true"><circle class="bg" cx="8" cy="8" r="6.5"/><circle class="fg" cx="8" cy="8" r="6.5" transform="rotate(-90 8 8)" stroke-dasharray="${(f * RING_C).toFixed(2)} ${RING_C.toFixed(2)}"/></svg>`;
function phasesHTML() {
  const w = S.w;
  return w.steps.map((k, i) => {
    let cls = "", icon = `<span class="pending"></span>`;
    if (i < w.cur || w.result === "ok") { cls = "done"; icon = ic("check", 15, "var(--ok)", 2.4); }
    else if (i === w.cur && w.result && w.result !== "ok") { cls = "fail"; icon = ic("x", 15, "var(--redtxt)", 2.4); }
    else if (i === w.cur) { cls = "cur"; icon = ring(stepFrac(i), "ring-cur"); }
    const tm = w.times[k] != null ? mmss(w.times[k]) : i === w.cur && !w.result ? `<span id="pct-cur">${Math.floor(stepFrac(i) * 100)}${NB}%</span>` : "";
    return `<li class="${cls}"><span class="ic">${icon}</span>${esc(stepLabel(k))}<span class="tm">${tm}</span></li>`;
  }).join("");
}
function logHTML() {
  const lines = S.w.log.slice(-400);
  return lines.map((l, i) => {
    const cls = /FAILED|error/i.test(l) ? "bad" : i === lines.length - 1 ? "last" : "";
    return cls ? `<span class="${cls}">${esc(l)}</span>` : esc(l);
  }).join("\n");
}
SCREENS.write = () => {
  const w = S.w, failed = w.result && w.result !== "ok";
  const pct = Math.floor(overall() * 100);
  const h1 = w.result === "stopped" ? t("wStopH") : failed ? t("wFailH") : t("wH");
  const right = failed ? backBtn("write-back") + nextBtn(true, "retry", t("retry")) : `<button class="btn2" data-act="stop" ${w.result ? "disabled" : ""}>${t("stop")}</button>`;
  return frame({
    h1, sub: failed ? t("wFailS") : t("wS"), fill: true,
    body: (failed && w.error ? errBox(w.error) : "") +
      `<div><div class="pct"><span class="big" id="w-pct">${pct}${NB}%</span><span class="mute" id="w-sub">${esc(w.sub)}</span><span class="dim" id="w-eta" style="margin-left:auto;font-size:13px"></span></div>
      <div class="bar${failed ? "" : ""}" style="margin-top:10px"><i id="w-bar" style="width:${pct}%${failed ? ";background:var(--faint)" : ""}"></i></div></div>
      <div class="write-grid"><ul class="phases" id="w-phases">${phasesHTML()}</ul>
      <div class="log"><div class="h"><span>fastboot</span><button class="iconbtn" data-act="copy-log" aria-label="${t("copyReport")}" title="${t("copyReport")}">${ic("copy", 15)}</button></div><pre id="w-log">${logHTML()}</pre></div></div>`,
    left: t("wFoot", { s: esc(S.tablet.serial), l: esc(S.summary.row.license), m: S.mode === "new" ? t("mNew") : t("mUpd") }), right,
  });
};
after.write = () => { const l = $("#w-log"); if (l) l.scrollTop = l.scrollHeight; };
let writePatch = 0;
function patchWrite() {
  if (S.screen !== "write" || writePatch) return;
  writePatch = requestAnimationFrame(() => {
    writePatch = 0;
    const w = S.w, pct = overall();
    const p = $("#w-pct"); if (p) p.textContent = Math.floor(pct * 100) + NB + "%";
    const b = $("#w-bar"); if (b) b.style.width = (pct * 100).toFixed(2) + "%";
    const s = $("#w-sub"); if (s) s.textContent = w.sub;
    const e = $("#w-eta");
    const el = (Date.now() - w.start) / 1000;
    if (e) e.textContent = pct > 0.04 && pct < 1 ? t("about", { t: eta(el * (1 - pct) / pct) }) : "";
    const ph = $("#w-phases");
    const key = `${w.cur}|${w.result}|${Object.keys(w.times).length}`;
    if (ph && ph.dataset.key === key && w.cur >= 0) {            // same step: move its ring only
      const f = stepFrac(w.cur), fg = $("#ring-cur .fg"), pc = $("#pct-cur");
      if (fg) fg.setAttribute("stroke-dasharray", `${(f * RING_C).toFixed(2)} ${RING_C.toFixed(2)}`);
      if (pc) pc.textContent = Math.floor(f * 100) + NB + "%";
    } else if (ph) { ph.innerHTML = phasesHTML(); ph.dataset.key = key; }
    const l = $("#w-log");
    if (l) { const stick = l.scrollTop + l.clientHeight >= l.scrollHeight - 30; l.innerHTML = logHTML(); if (stick) l.scrollTop = l.scrollHeight; }
  });
}
// the rings and the bar keep moving between fastboot's reports
setInterval(() => { if (S.screen === "write" && S.w && !S.w.result) patchWrite(); }, 150);
async function startWrite() {
  S.w = newWrite();
  S.done = null; S.act = null;
  show("write");
  try { await App().Write(S.mode); } catch (e) { S.w.result = "failed"; S.w.error = String(e); render(); }
}

// ---------------------------------------------------------------- 7 done
SCREENS.done = () => {
  const r = S.summary.row, d = S.done;
  let act = "";
  if (S.mode === "new") {
    const a = S.act;
    let inner;
    if (!S.info.session) inner = `<div class="qr-empty">${ic("qr", 34)}</div><div><div class="eyebrow">${t("actEyebrow", { l: esc(r.license) })}</div><p class="mute" style="margin:10px 0 0">${t("actLocal", { l: esc(r.license) })}</p></div>`;
    else if (!a) inner = `<div class="qr-empty"><span class="spin"></span></div><div></div>`;
    else if (a.error) inner = `<div class="qr-empty">${ic("qr", 34)}</div><div><div class="eyebrow">${t("actEyebrow", { l: esc(r.license) })}</div><p class="red-t sel" style="margin:10px 0 0">${esc(a.error)}</p></div>`;
    else if (a.revoked) inner = `<div class="qr-empty">${ic("qr", 34)}</div><div><div class="eyebrow">${t("actEyebrow", { l: esc(r.license) })}</div><p class="mute" style="margin:10px 0 0">${t("actRevoked", { l: esc(r.license) })}</p></div>`;
    else if (S.activated) inner = activatedHTML(r);
    else if (a.code) inner = `<div class="qr">${a.qr_svg}</div><div><div class="eyebrow">${t("actEyebrow", { l: esc(r.license) })}</div>
        <p style="margin:12px 0 0;font-size:15px">${t("actHow")}</p>
        <div class="mute" style="font-size:13px;margin-top:16px">${t("orType")}</div>
        <div style="display:flex;align-items:center;gap:6px;margin-top:4px"><span class="bigcode">${esc(r.license)} · ${esc(a.code)}</span>
        <button class="iconbtn" data-act="copy-act" aria-label="${t("copyCode")}" title="${t("copyCode")}">${ic("copy", 15)}</button></div>
        <p class="dim" style="font-size:13px;margin:12px 0 0">${t("actOnce")}</p>${waitingHTML()}</div>`;
    else inner = `<div class="qr-empty">${ic("qr", 34)}</div><div><div class="eyebrow">${t("actEyebrow", { l: esc(r.license) })}</div>
        <p style="margin:12px 0 16px;font-size:15px;line-height:1.55">${t("actUsed", { l: esc(r.license) })}</p>${nextBtn(true, "renew", t("actNew"), S.actBusy)}</div>`;
    act = `<div class="act${S.activated ? " act-ok" : ""}">${inner}</div>`;
  }
  return frame({
    h1: t("doneH"), sub: S.mode !== "new" ? t("doneUpdS") : t(S.activated ? "doneActS" : "doneNewS", { l: esc(r.license) }),
    body: `<div class="okbar"><span class="c">${ic("check", 15, "#fff", 2.6)}</span><span>${t("rebooting", { s: esc(d.serial), d: dur(d.seconds) })}</span></div>` + act,
    right: `<button class="btn2" data-act="quit">${t("close")}</button>` + nextBtn(true, "another", t("another")),
  });
};
const waitingHTML = () => `<div class="act-wait" role="status"><span class="pulse"></span>${t("actWaiting")}</div>`;
function activatedHTML(r) {
  const a = S.activated, dev = a.device || {};
  const at = a.activated_at ? new Date(a.activated_at * 1000) : new Date();
  const time = at.toLocaleTimeString(LANG === "it" ? "it-IT" : "en-GB", { hour: "2-digit", minute: "2-digit" });
  const what = [dev.model, dev.serial].filter(Boolean).map(esc).join(" · ");
  return `<div class="act-check">${ic("check", 44, "#fff", 2.4)}</div><div><div class="eyebrow ok-t">${t("actEyebrow", { l: esc(r.license) })}</div>
    <p style="margin:10px 0 0;font-size:20px;font-weight:600">${t("actDone")}</p>
    <p class="mute" style="margin:6px 0 16px">${t("actDoneAt", { t: time })}${what ? ` · <span class="sel">${what}</span>` : ""}</p>
    <button class="btn2" data-act="open-license">${ic("ext", 15)}${t("openCitadel")}</button></div>`;
}
async function loadActivation(renew) {
  if (!S.info.session) return;
  S.actBusy = renew;
  if (renew) render();
  try { S.act = await App().Activation(S.summary.row.license, renew); } catch (e) { S.act = { error: String(e) }; }
  S.actBusy = false;
  render();
  // keep a request open on Citadel: the card turns green the moment the tablet uses the license
  if (S.act && !S.act.error && !S.act.revoked && !S.activated) {
    App().WatchActivation(S.summary.row.license, S.act.activated_at || 0, S.act.code || "");
  }
}

// ---------------------------------------------------------------- settings
const SECTIONS = ["account", "space", "diag", "fastboot", "history", "lang", "info"];
const SEC_T = { account: "sAccount", space: "sSpace", diag: "sDiag", fastboot: "sFastboot", history: "sHistory", lang: "sLang", info: "sInfo" };
SCREENS.settings = () => {
  const sec = S.set.section;
  const nav = `<nav class="set-nav"><button class="back" data-act="close-settings">${ic("back", 15)}${t("toSetup")}</button>
    ${SECTIONS.map((s) => `<button class="${s === sec ? "on" : ""}" data-act="sec:${s}">${t(SEC_T[s])}</button>`).join("")}</nav>`;
  return `<section class="set">${nav}<div class="set-main">${S.error ? errBox(S.error) : ""}${SET[sec]()}</div></section>`;
};
const SET = {};
const secHead = (title, sub) => `<div><h1>${title}</h1>${sub ? `<p class="sub">${sub}</p>` : ""}</div>`;
const kv = (rows) => `<div class="box kv">${rows.map(([k, v]) => `<div class="r"><span class="k">${k}</span><span class="sel" style="min-width:0">${v}</span></div>`).join("")}</div>`;

SET.account = () => {
  const s = S.info.session;
  if (!s) return secHead(t("sAccount"), t("accNone")) + `<div>${nextBtn(true, "settings-signin", t("accIn"))}</div>`;
  return secHead(t("sAccount"), t("accS")) + kv([
    [t("accUser"), esc(s.user)],
    [t("accCitadel"), `${esc(s.instance)} · ${esc(s.host)}`],
    ...(s.linked_at ? [[t("accLinked"), `${when(s.linked_at, true)} ${t("fromHere")}`]] : []),
    ...(s.expires_at ? [[t("accUntil"), day(s.expires_at)]] : []),
  ]) + `<div style="display:flex;align-items:center;gap:14px"><button class="btn2" data-act="signout">${ic("logout", 15)}${t("accOut")}</button><span class="dim" style="font-size:13px">${t("accOutNote")}</span></div>`;
};

const KIND_COLOR = { base: "var(--blue)", baseOld: "var(--warn)", license: "var(--ok)", licenseOld: "#7c7c86", partial: "#7c7c86", work: "var(--violet)" };
function cacheLabel(e) {
  if (e.kind === "base") return t("base", { r: esc(e.release) }) + (e.unused ? " · " + t("unusedT") : "");
  if (e.kind === "license") return (e.unused ? t("oldImg", { l: esc(e.license), b: e.build }) : t("licImg", { l: esc(e.license), b: e.build }));
  if (e.kind === "partial") return t("partial");
  return t("work");
}
function cacheGroups() {
  // work files and partial downloads are shown as one line each
  const c = S.set.cache; if (!c) return [];
  const out = [], merged = {};
  for (const e of c.entries || []) {
    if (e.kind === "work" || e.kind === "partial") {
      const g = merged[e.kind] || (merged[e.kind] = { key: e.kind, kind: e.kind, label: cacheLabel(e), bytes: 0, paths: [], unused: true });
      g.bytes += e.bytes; g.paths.push(e.path);
    } else {
      out.push({ key: e.path, kind: e.kind, label: cacheLabel(e), bytes: e.bytes, paths: [e.path], unused: e.unused,
        color: KIND_COLOR[e.kind + (e.unused ? "Old" : "")] });
    }
  }
  for (const k of ["partial", "work"]) if (merged[k]) out.push({ ...merged[k], color: KIND_COLOR[k] });
  return out;
}
SET.space = () => {
  const c = S.set.cache;
  if (!c) return secHead(t("sSpace"), t("spS")) + `<span class="spin"></span>`;
  const groups = cacheGroups();
  const total = groups.reduce((a, g) => a + g.bytes, 0);
  const sel = groups.filter((g) => S.set.sel[g.key]);
  const freeB = sel.reduce((a, g) => a + g.bytes, 0);
  const R = 62, L = 2 * Math.PI * R;
  let off = 0;
  const arcs = total ? groups.map((g) => {
    const len = (g.bytes / total) * L, gap = groups.length > 1 ? Math.min(3, len / 3) : 0;
    const a = `<circle cx="80" cy="80" r="${R}" fill="none" stroke="${g.color}" stroke-width="18" stroke-dasharray="${Math.max(0, len - gap)} ${L}" stroke-dashoffset="${-off}" opacity="${S.set.sel[g.key] || !sel.length ? 1 : .35}" transform="rotate(-90 80 80)"/>`;
    off += len; return a;
  }).join("") : `<circle cx="80" cy="80" r="${R}" fill="none" stroke="#25252b" stroke-width="18"/>`;
  const legend = groups.length ? groups.map((g) => `<label data-act="toggle-cache" data-k="${esc(g.key)}"><span class="cb${S.set.sel[g.key] ? " on" : ""}">${S.set.sel[g.key] ? ic("check", 11, "#fff", 3) : ""}</span>
      <span class="sw" style="background:${g.color}"></span><span>${g.label}</span><span class="sz">${size(g.bytes)}</span></label>`).join("")
    : `<p class="note">${t("emptyCache")}</p>`;
  return secHead(t("sSpace"), t("spS")) + `<div class="donut-wrap"><div class="donut"><svg width="160" height="160" viewBox="0 0 160 160" role="img" aria-label="${size(total)}">${arcs}</svg>
      <div class="mid"><b>${size(total)}</b><span class="mute" style="font-size:12px">${t("inCache")}</span></div></div>
      <div style="flex:1;min-width:0;display:flex;flex-direction:column;gap:12px"><div class="legend">${legend}</div>
      <div style="display:flex;align-items:center;gap:12px">${nextBtn(freeB > 0, "free-cache", freeB ? t("free", { s: size(freeB) }) : t("nothing"), S.set.busy === "free")}<span class="dim" style="font-size:13px">${t("cacheNote")}</span></div></div></div>
    <div><h2 class="sec-t">${t("workdir")}</h2><div style="display:flex;align-items:center;gap:16px">
      <span class="mono sel" style="font-size:13px;flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(c.workdir)}">${esc(shortDir(c.workdir))}</span>
      <span class="status"><span class="dot${c.free >= c.need ? "" : " bad"}"></span>${t("freeOf", { f: size(c.free), n: size(c.need) })}</span>
      <button class="btn2 sm" data-act="change-workdir">${ic("folder", 15)}${t("change")}</button></div></div>`;
};

SET.diag = () => {
  const d = S.set.diag;
  const head = secHead(t("sDiag"), t("diagS"));
  if (!d) return head + `<span class="spin"></span>`;
  const icon = (st) => st === "ok" ? ic("check", 16, "var(--ok)", 2.4) : st === "warn" ? `<span class="dot warn"></span>` : ic("x", 16, "var(--redtxt)", 2.4);
  const rows = d.map((r) => {
    let title = "", det = "";
    if (r.id === "fastboot") {
      title = t("dFastboot");
      if (r.state === "ok") { const [src, ver, path] = r.detail.split("|"); det = `${t({ downloaded: "srcDownloaded", chosen: "srcChosen", beside: "srcBeside", path: "srcPath" }[src] || "srcPath")} · ${esc(ver)} · <span class="mono">${esc(path)}</span>`; }
      else det = esc(r.detail);
    } else if (r.id === "usb") {
      title = t("dUsb"); det = r.state === "ok" ? t("dUsbOk") : r.detail === "denied" ? t("dUsbDenied") : r.detail === "unknown" ? t("dUsbUnknown") + ". " + t("dUsbD") : esc(r.detail);
    } else if (r.id === "tablet") {
      title = t("dTablet"); det = r.detail ? `<span class="mono">${esc(r.detail)}</span>` : t("dTabletNone");
    } else if (r.id === "space") {
      const [free] = r.detail.split("|"); title = t("dSpace"); det = t("dSpaceD", { f: size(Number(free)) });
    } else if (r.id === "citadel") {
      title = t("dCitadel");
      if (r.state === "ok") { const [h, ms] = r.detail.split("|"); det = t("dCitadelD", { h: esc(h), ms }); } else det = esc(r.detail);
    }
    const fix = r.fix === "udev" ? `<button class="btn2 sm" data-act="install-udev" ${S.set.busy === "udev" ? "disabled" : ""}>${S.set.busy === "udev" ? '<span class="spin"></span>' : ""}${t("udevBtn")}</button>` : "";
    return `<div class="r"><span style="width:18px;display:grid;place-items:center">${icon(r.state)}</span><div style="flex:1;min-width:0"><div class="t">${title}</div><div class="d sel">${det}</div></div>${fix}</div>`;
  }).join("");
  const at = new Date(S.set.diagAt).toLocaleTimeString(LANG === "it" ? "it-IT" : "en-GB", { hour: "2-digit", minute: "2-digit" });
  return head + `<div class="box diag">${rows}</div><div style="display:flex;align-items:center;gap:10px">
    <button class="btn2" data-act="diag-again" ${S.set.busy === "diag" ? "disabled" : ""}>${ic("refresh", 15)}${t("repeat")}</button>
    <button class="btn2" data-act="diag-copy">${ic("copy", 15)}${t("copyReport")}</button><span class="dim" style="font-size:13px;margin-left:6px">${t("lastCheck", { t: at })}</span></div>`;
};

SET.fastboot = () => {
  const f = S.set.fb, p = S.info.prefs;
  const head = secHead(t("sFastboot"), t("fbS"));
  if (!f) return head + `<span class="spin"></span>`;
  const mine = !!p.fastboot;
  const dlRight = !f.available ? "" : f.downloaded ? `<span class="tag ok-t">${t("fbDlHave")}</span>`
    : `<span class="btn2 sm" data-act="pt-download" role="button">${S.set.busy === "pt" ? '<span class="spin"></span>' : ic("download", 15)}${t("fbDlBtn")}</span>`;
  const dl = opt(!mine, "fb:dl", "", t("fbDl"), f.available ? t("fbDlD", { v: S.info.pt_version }) : t("fbNoPt"), dlRight);
  const pick = opt(mine, "fb:mine", "", t("fbMine"), t("fbMineD"));
  const path = `<div style="display:flex;align-items:center;gap:10px;margin-left:52px"><span class="mono sel" style="flex:1;min-width:0;font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:${mine ? "var(--text)" : "var(--dim)"}">${esc(p.fastboot || t("fbNone"))}</span>
    <button class="btn2 sm" data-act="fb-browse">${ic("folder", 15)}${t("browse")}</button></div>`;
  const using = f.path ? `<p class="note">${t("fbUsing", { p: `<span class="mono">${esc(f.path)}</span>`, v: esc(f.version || "?") })}</p>` : f.error ? `<p class="note red-t">${esc(f.error)}</p>` : "";
  return head + `<div class="opts" style="max-width:720px">${dl}${pick}${path}</div>` + using +
    (S.set.busy === "pt" && S.prep.total ? `<div style="max-width:720px"><div class="bar"><i style="width:${(100 * S.prep.done / S.prep.total).toFixed(1)}%"></i></div><p class="note">${t("fbDownloading")}</p></div>` : "");
};

SET.history = () => {
  const h = S.set.hist;
  const head = secHead(t("hH"), t("hS"));
  if (!h) return head + `<span class="spin"></span>`;
  if (!h.length) return head + `<div class="box"><div class="empty">${t("hNone")}</div></div>`;
  const res = (r) => r.result === "ok" ? `<span class="status"><span class="dot"></span>${t("hOk")}</span>` : r.result === "stopped" ? `<span class="status"><span class="dot warn"></span>${t("hStop")}</span>` : `<span class="status"><span class="dot bad"></span>${t("hFail")}</span>`;
  const rec = S.set.rec;
  const table = `<div class="box"><table class="t"><thead><tr><th>${t("hDate")}</th><th>${t("hTablet")}</th><th>${t("hLic")}</th><th>${t("hMode")}</th><th>${t("hRes")}</th><th style="text-align:right">${t("hDur")}</th></tr></thead><tbody>
    ${h.map((r) => `<tr class="${rec && rec.id === r.id ? "on" : ""}" data-act="hist" data-id="${esc(r.id)}"><td class="nowrap">${when(r.start)}</td><td class="mono" style="font-size:13px">${esc(r.serial)}</td>
      <td class="mono" style="font-size:13px">${esc(r.license)}</td><td>${r.mode === "new" ? t("hNew") : t("hUpd")}</td><td>${res(r)}</td><td style="text-align:right" class="mute nowrap">${dur(r.seconds)}</td></tr>`).join("")}</tbody></table></div>`;
  const log = rec ? `<div class="log" style="height:260px"><div class="h"><span>${t("hLog", { d: when(rec.start), s: esc(rec.serial) })}</span><button class="iconbtn" data-act="hist-copy" aria-label="${t("copyReport")}" title="${t("copyReport")}">${ic("copy", 15)}</button></div>
    <pre>${(rec.log || []).map((l) => /FAILED|error/i.test(l) ? `<span class="bad">${esc(l)}</span>` : esc(l)).join("\n")}${rec.error ? `\n<span class="bad">${esc(rec.error)}</span>` : ""}</pre></div>` : "";
  return head + table + log;
};

SET.lang = () => {
  const cur = S.info.prefs.lang || "";
  return secHead(t("sLang"), t("langS")) + `<div class="opts langs">${opt(cur === "", "lang:", "", t("langAuto"), t("langAutoD"))}${opt(cur === "it", "lang:it", "", "Italiano", "")}${opt(cur === "en", "lang:en", "", "English", "")}</div>`;
};

SET.info = () => secHead(t("sInfo"), t("infoS")) + kv([
  [t("iVer"), `<span class="mono">${esc(S.info.version)}</span>`],
  [t("iSys"), esc(S.info.os)],
  [t("iTab"), "Lenovo Tab M8 HD (TB-8505F)"],
]) + `<div style="display:flex;flex-direction:column;gap:10px;align-items:flex-start">
  <button class="link" data-act="url" data-u="https://github.com/ImJstNickDev/lvs-citadel/blob/main/docs/guida.md">${t("iGuide")}</button>
  <button class="link" data-act="url" data-u="https://github.com/ImJstNickDev/lvs-citadel/blob/main/installer/go.mod">${t("iLic")}</button>
  <button class="link" data-act="url" data-u="https://github.com/ImJstNickDev/lvs-citadel/tree/main/installer">${t("iSrc")}</button>
  <span class="dim" style="font-size:13px">${t("iFonts")}</span></div>`;

async function openSettings(section) {
  if (S.screen !== "settings") S.set.from = S.screen;
  S.error = "";
  S.screen = "settings";
  S.set.section = section || S.set.section;
  render();
  await loadSection();
}
async function loadSection() {
  const s = S.set.section;
  try {
    if (s === "space") { S.set.cache = await App().Cache(); S.set.sel = {}; for (const g of cacheGroups()) if (g.unused) S.set.sel[g.key] = true; }
    if (s === "diag") { S.set.diag = null; render(); S.set.diag = (await App().Diagnostics()) || []; S.set.diagAt = Date.now(); }
    if (s === "fastboot") S.set.fb = await App().FastbootInfo();
    if (s === "history") { S.set.hist = (await App().History()) || []; S.set.rec = null; }
    if (s === "account" || s === "lang" || s === "info") await refreshInfo();
  } catch (e) { S.error = String(e); }
  if (S.screen === "settings") render();
}
function closeSettings() {
  S.error = "";
  S.screen = S.set.from || "start";
  if (S.screen === "settings") S.screen = "start";
  render();
  if (S.screen === "tablet") startWatch();
}

// ---------------------------------------------------------------- actions
const ACT = {
  "path:citadel": () => { S.path = "citadel"; render(); },
  "path:local": () => { S.path = "local"; render(); },
  "start-next": async () => {
    S.picked = ""; S.query = "";
    if (S.path === "local") { show("local"); loadList(false); return; }
    if (S.info.session) { show("images"); loadList(true); return; }
    S.sign = { ...S.sign, error: "", link: null, editing: !S.sign.addr };
    show("signin");
    if (S.sign.addr) startSignIn();
  },
  "edit-addr": () => { App().CancelSignIn(); S.sign.editing = true; S.sign.link = null; render(); },
  "copy-code": () => copy(S.sign.link.user_code),
  "copy-link": () => copy(S.sign.link.verification_uri_complete),
  "open-link": () => App().OpenURL(S.sign.link.verification_uri_complete),
  "new-code": () => startSignIn(),
  "sign-back": () => { App().CancelSignIn(); S.sign.link = null; show("start"); },
  pick: (el) => { if (S.prep.busy) return; S.picked = el.dataset.l; render(); },
  prepare: () => prepare(),
  back: () => {
    if (S.prep.busy) return;
    const prev = { images: "start", local: "start", mode: S.path === "local" ? "local" : "images", tablet: "mode", confirm: "tablet" }[S.screen] || "start";
    if (S.screen === "tablet") App().StopWatch();
    show(prev);
    if (prev === "tablet") startWatch();
    if (prev === "images" || prev === "local") loadList(prev === "images");
  },
  "choose-file": async () => { try { const p = await App().ChooseFile(); if (p) addFiles([p]); } catch (e) { fail(e); } },
  "mode:update": () => { S.mode = "update"; render(); },
  "mode:new": () => { S.mode = "new"; render(); },
  "to-tablet": () => { show("tablet"); startWatch(); },
  "open-diag": () => { App().StopWatch(); openSettings("diag"); },
  "to-confirm": () => { if (!S.tablet || !S.tablet.ready) return; App().StopWatch(); S.confirm = ""; show("confirm"); },
  write: () => {
    if (S.mode === "new" && S.confirm.trim().toUpperCase() !== t("eraseWord")) return;
    startWrite();
  },
  stop: async () => {
    if (await dialog({ title: t("stopQ"), text: t("stopD"), ok: t("stop"), cancel: t("keepGoing"), danger: true })) App().Stop();
  },
  retry: () => { show("tablet"); startWatch(); },
  "write-back": () => { show("mode"); },
  "copy-log": () => copy(S.w.log.join("\n")),
  "copy-act": () => copy(`${S.summary.row.license} ${S.act.code}`),
  renew: () => loadActivation(true),
  "open-license": () => App().OpenURL(`${S.info.session.url}/licenses/${parseInt(S.summary.row.license, 10)}`),
  quit: () => { App().StopActivation(); window.runtime.Quit(); },
  another: () => { App().StopActivation(); S.activated = null; S.picked = ""; S.summary = null; S.tablet = null; show(S.path === "local" ? "local" : "images"); loadList(S.path !== "local"); },
  gear: () => (S.screen === "settings" ? closeSettings() : openSettings()),
  "open-account": () => openSettings("account"),
  "close-settings": () => closeSettings(),
  "settings-signin": () => { S.path = "citadel"; S.screen = "start"; ACT["start-next"](); },
  signout: async () => { try { await App().SignOut(); await refreshInfo(); render(); } catch (e) { fail(e); } },
  "toggle-cache": (el) => { const k = el.dataset.k; S.set.sel[k] = !S.set.sel[k]; render(); },
  "free-cache": async () => {
    const paths = cacheGroups().filter((g) => S.set.sel[g.key]).flatMap((g) => g.paths);
    if (!paths.length) return;
    S.set.busy = "free"; render();
    try { const n = await App().RemoveCache(paths); toast(t("freed", { s: size(n) })); } catch (e) { S.error = String(e); }
    S.set.busy = ""; await loadSection();
  },
  "change-workdir": async () => {
    try {
      const d = await App().ChooseFolder(); if (!d) return;
      await App().SetPrefs({ ...S.info.prefs, workdir: d }); await refreshInfo(); await loadSection();
    } catch (e) { fail(e); }
  },
  "install-udev": async () => {
    S.set.busy = "udev"; render();
    try { await App().InstallUdevRule(); toast(t("udevDone")); } catch (e) { S.error = String(e); }
    S.set.busy = ""; await loadSection();
  },
  "diag-again": async () => { S.set.busy = "diag"; await loadSection(); S.set.busy = ""; render(); },
  "diag-copy": () => copy(`LVS Installer ${S.info.version} · ${S.info.os}\n` + (S.set.diag || []).map((r) => `${r.id}: ${r.state} ${r.detail}`).join("\n")),
  "fb:dl": async () => { await App().SetPrefs({ ...S.info.prefs, fastboot: "" }); await refreshInfo(); await loadSection(); },
  "fb:mine": async () => { if (!S.info.prefs.fastboot) return ACT["fb-browse"](); },
  "fb-browse": async () => {
    try {
      const p = await App().ChooseFastboot(); if (!p) return;
      await App().SetPrefs({ ...S.info.prefs, fastboot: p }); await refreshInfo(); await loadSection();
    } catch (e) { fail(e); }
  },
  "pt-download": async () => {
    if (S.set.busy) return;
    S.set.busy = "pt"; S.prep = { busy: false, done: 0, total: 0 }; render();
    try { await App().DownloadPlatformTools(); } catch (e) { S.error = String(e); }
    S.set.busy = ""; S.prep.total = 0; await loadSection();
  },
  hist: async (el) => { try { S.set.rec = await App().HistoryRecord(el.dataset.id); render(); } catch (e) { fail(e); } },
  "hist-copy": () => copy((S.set.rec.log || []).join("\n") + (S.set.rec.error ? "\n" + S.set.rec.error : "")),
  url: (el) => App().OpenURL(el.dataset.u),
};
for (const s of SECTIONS) ACT["sec:" + s] = () => { S.error = ""; S.set.section = s; render(); loadSection(); };
for (const l of ["", "it", "en"]) ACT["lang:" + l] = async () => { await App().SetPrefs({ ...S.info.prefs, lang: l }); await refreshInfo(); render(); };

document.addEventListener("click", (e) => {
  const el = e.target.closest("[data-act]");
  if (!el || el.disabled || !el.dataset.act) return;
  const fn = ACT[el.dataset.act];
  if (fn) { e.preventDefault(); fn(el); }
});
document.addEventListener("input", (e) => {
  const id = e.target.id;
  if (id === "q") { S.query = e.target.value; const pos = e.target.selectionStart; render(); const q = $("#q"); q.focus(); q.setSelectionRange(pos, pos); }
  if (id === "addr") S.sign.addr = e.target.value;
  if (id === "conf") {
    S.confirm = e.target.value;
    const good = S.confirm.trim().toUpperCase() === t("eraseWord");
    e.target.classList.toggle("good", good);
    $("#conf-btn").innerHTML = nextBtn(good, "write", t("eraseBtn"));
  }
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && e.target.id === "addr" && S.sign.addr.trim()) { e.preventDefault(); startSignIn(); }
  if (e.key === "Enter" && e.target.id === "conf") { e.preventDefault(); ACT.write(); }
  if (e.key === "Escape" && S.screen === "signin" && S.sign.editing && S.sign.link === null && S.sign.addr) { S.sign.editing = false; render(); }
});

// drop zone highlight (files themselves arrive through the "drop" event from Go)
document.addEventListener("dragover", (e) => { e.preventDefault(); const d = $("#drop"); if (d) d.classList.add("over"); });
document.addEventListener("dragleave", (e) => { if (!e.relatedTarget) { const d = $("#drop"); if (d) d.classList.remove("over"); } });
document.addEventListener("drop", (e) => { e.preventDefault(); const d = $("#drop"); if (d) d.classList.remove("over"); });

// ---------------------------------------------------------------- events from Go
function wireEvents() {
  onEvent("drop", (paths) => { if (["start", "local", "images"].includes(S.screen) && !S.prep.busy) addFiles(paths); });
  onEvent("signin", async (r) => {
    if (S.screen !== "signin") return;
    if (r.error) { S.sign.error = r.error; S.sign.link = null; render(); return; }
    await refreshInfo();
    S.picked = ""; show("images"); loadList(true);
  });
  onEvent("progress", (p) => {
    if (S.screen === "write" && S.w) {
      const w = S.w;
      if (p.label.startsWith("write ")) {
        if (!w.prog || w.prog.done !== p.done) w.prog = { done: p.done, total: p.total, at: Date.now(), chunks: true };
        w.sub = t("part", { p: p.label.slice(6), n: Math.min(p.done + 1, p.total), m: p.total });
      } else if (p.label.startsWith("check ")) {
        w.prog = { done: p.done, total: p.total, at: Date.now(), chunks: false };
        w.sub = t("checkFile", { f: p.label.slice(6) });
      }
      patchWrite();
      return;
    }
    S.prep.done = p.done; S.prep.total = p.total;
    const fl = $("#foot-left"); if (fl && S.prep.busy) fl.textContent = prepLeft("");
    const rb = $("#rowbar");
    if (rb) rb.style.width = (100 * p.done / p.total).toFixed(1) + "%";
    else if (S.prep.busy && (S.screen === "images" || S.screen === "local")) render();
    if (S.screen === "settings" && S.set.busy === "pt") render();
  });
  onEvent("phase", (p) => {
    if (S.screen !== "write" || !S.w) return;
    const w = S.w, i = w.steps.indexOf(p.step);
    if (i >= 0) {
      const now = Date.now();
      if (w.cur >= 0 && w.cur < i) {
        const k = w.steps[w.cur], secs = (now - w.stepStart) / 1000;
        w.times[k] = secs;
        if (k.startsWith("flash:") || k === "delta") { w.flashBytes += w.weights[w.cur]; w.flashSecs += secs; }
      }
      if (i !== w.cur) { w.cur = i; w.prog = null; w.stepStart = now; w.sub = stepLabel(p.step); }
    }
    w.log.push("== " + p.label);
    patchWrite();
  });
  onEvent("output", (line) => { if (S.w && !S.w.result) { S.w.log.push(line); patchWrite(); } });
  onEvent("tablet", (c) => { S.tablet = c; patchTablet(); });
  onEvent("activation", (e) => {
    S.act = e.state;
    if (e.activated) S.activated = e.state;
    if (S.screen === "done") render();
  });
  onEvent("done", (d) => {
    const w = S.w; if (!w) return;
    if (w.cur >= 0 && w.times[w.steps[w.cur]] == null && d.ok) w.times[w.steps[w.cur]] = (Date.now() - w.stepStart) / 1000;
    if (d.ok) {
      w.result = "ok"; S.done = d; S.act = null; S.activated = null;
      show("done");
      if (S.mode === "new") loadActivation(false);
    } else {
      w.result = d.stopped ? "stopped" : "failed"; w.error = d.error || "";
      if (S.screen === "write") render();
    }
  });
}

// ---------------------------------------------------------------- start
function fatal(e) {
  const b = document.getElementById("body");
  if (b) b.innerHTML = `<section class="screen"><main class="main">${errBox(String(e) + (e && e.stack ? "\n" + e.stack : ""))}</main></section>`;
}
window.addEventListener("error", (e) => fatal(e.error || e.message));
window.addEventListener("unhandledrejection", (e) => fatal(e.reason));

// Wails injects window.go and window.runtime; wait for them instead of racing the page load
function ready() {
  return new Promise((resolve, reject) => {
    const t0 = Date.now();
    (function poll() {
      if (window.go && window.go.main && window.go.main.App && window.runtime) resolve();
      else if (Date.now() - t0 > 10000) reject(new Error("Wails bindings not available: go=" + typeof window.go + " runtime=" + typeof window.runtime + " wailsbindings=" + String(window.wailsbindings).slice(0, 200) + " scripts=" + [...document.scripts].map((s) => s.src).join(",")));
      else setTimeout(poll, 20);
    })();
  });
}

(async function main() {
  await ready();
  try { S.sign.addr = localStorage.getItem("citadel") || ""; } catch (_) { /* storage is optional */ }
  await refreshInfo();
  // --scale: the whole page grows or shrinks (the window was sized to match)
  if (S.info.scale && S.info.scale !== 1) document.documentElement.style.zoom = String(S.info.scale);
  if (S.info.session) S.sign.addr = S.info.session.url;
  wireEvents();
  render();
  App().Cache().then((c) => { S.set.cache = c; }).catch(() => {});
})();
