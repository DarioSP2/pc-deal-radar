# 🎯 PC Deal Radar (RTX 5070 Ti & 4080 Super VR Monitor)

Monitor automatico 24/7 **a costo zero** pensato per il tuo acquisto PC sim-racing PSVR2 entro metà gennaio 2027 (tetto **2.500 €**, **2.415 €** netti con adattatore PSVR2):

* **Gira in cloud (GitHub Actions)** ogni 10 minuti su repo pubblico (gratis e illimitato; se usi un repo privato imposta `*/30 * * * *` in `.github/workflows/radar.yml`) → **Surface spento**, zero server da gestire.
* **Canali diretti inclusi:** Tom's Hardware Mercatino + Valutazione, DrivingItalia Mercatino Sim-Racing, HWUpgrade Mercatino (`f=44`/`f=45`), **Telegram `@JustTrackIt`** (drop Amazon/Warehouse filtrati su 5070 Ti / 4080S / DDR5 / NVMe) + **Hub Email IMAP**.
* **Un solo posto sul telefono:**
  1. **Bot Telegram bi-direzionale:** ti manda notifiche push solo per i veri match e accetta comandi/annunci incollati da te (es. Facebook Marketplace, Wallapop o riepiloghi di **Meta Muse**).
  2. **Dashboard Web mobile-first (GitHub Pages):** tutte le piste deduplicate, ordinate per punteggio, con filtri rapidi, **Calcolatore Ibrido live**, pulsanti copia-messaggio e **Checklist 15 minuti** per il ritiro a mano a Bologna.
* **Filtri rigidi fascia alta (`config/rules.json`):**
  * **Priorità assoluta:** **RTX 5070 Ti 16 GB** (PC completo `≤ 2.800 €`, alert `🔥` se `≤ 2.450 €`; GPU singola `≤ 1.380 €`).
  * **Eccezione "Affarone":** **RTX 4080 Super 16 GB** (PC completo **solo** `≤ 2.200 €`, GPU singola **solo** `≤ 1.050 €`).
  * **Componenti ibridi AM5:** Blocco X3D+Mobo+32GB (`≤ 650 €`), 32 GB DDR5-6000 (`≤ 270 €`), 2 TB NVMe PCIe 4.0 (`≤ 210 €`).
  * **Scarto automatico:** RTX 4070 Ti Super, RTX 4080 liscia, RTX 5070 12 GB, tutte le AMD, laptop, custom loop, ITX, "visto e piaciuto", "solo scatola".
  * **Anti-truffa:** qualsiasi prezzo sotto la soglia minima realistica viene marcato `⚠️ SOSPETTO TRUFFA / ESCA`.

---

## 🚀 Setup rapido in 10 minuti (Cloud Gratis)

### 1. Crea il Bot Telegram (2 minuti)
1. Su Telegram cerca **`@BotFather`** → invia `/newbot` → scegli nome e username (es. `MioPcRadarBot`) → copia il **Token** (`TELEGRAM_BOT_TOKEN`).
2. Avvia la chat col tuo nuovo bot premendo **Avvia** (scrivi `ciao`).
3. Recupera il tuo **Chat ID** (`TELEGRAM_CHAT_ID`) aprendo nel browser `https://api.telegram.org/bot<IL_TUO_TOKEN>/getUpdates` e copiando il numero in `"chat":{"id": 123456789}`.

### 2. Carica il progetto su GitHub e attiva la Dashboard (3 minuti)
1. Crea un repository su GitHub (es. `pc-deal-radar`).
   * **Nota privacy:** con GitHub Free, **GitHub Pages** richiede un repository **pubblico** (il software non salva mai indirizzi email, password o cognomi di venditori nei JSON pubblici). Se preferisci un repository **privato**, puoi comunque usare **GitHub Actions + Bot Telegram** gratis (fino a 2.000 min/mese; il cron ogni 20 min consuma ~700 min/mese).
2. Carica questa cartella sul repository:
   ```powershell
   git init
   git add .
   git commit -m "Initial PC Deal Radar"
   git branch -M main
   git remote add origin https://github.com/<TUO_USER>/pc-deal-radar.git
   git push -u origin main
   ```
3. Attiva **GitHub Pages**: `Settings` → `Pages` → Source: `Deploy from a branch` → Branch `main`, folder `/docs` → `Save`.
   * Dopo ~1 minuto la Dashboard sarà online su `https://<TUO_USER>.github.io/pc-deal-radar/` (su iPhone/Android fai **"Aggiungi a schermata Home"**!).
4. Inserisci i segreti in `Settings` → `Secrets and variables` → `Actions` → `New repository secret`:
   * `TELEGRAM_BOT_TOKEN` → token di BotFather
   * `TELEGRAM_CHAT_ID` → il tuo ID numerico
   * `DASHBOARD_URL` → `https://<TUO_USER>.github.io/pc-deal-radar/`
   * *(Per l'Hub Email, vedi punto 3)*: `IMAP_USER`, `IMAP_PASSWORD`, `IMAP_FOLDER` (`PC-Radar`).
5. Vai nella tab **Actions** → seleziona **PC Deal Radar 24/7** → clicca **Run workflow** per il primo scan immediato!

---

### 3. Collega l'Hub Email per Subito, eBay, Idealo, Geizhals, Keepa e Trovaprezzi (5 minuti)
Invece di fare scraping fragile che viene bloccato da Cloudflare, fai arrivare gli alert email nativi in una singola etichetta Gmail:

1. **Su Gmail:**
   * Crea l'etichetta **`PC-Radar`**.
   * Crea un **Filtro Gmail** (*Impostazioni → Filtri*) con Da:
     `subito.it OR ebay.it OR ebay.de OR idealo.it OR idealo.de OR trovaprezzi.it OR geizhals.eu OR geizhals.de OR keepa.com OR muse.ai`
     → azioni: **Applica etichetta `PC-Radar`** + (consigliato) **Ignora la posta in arrivo** così la tua inbox resta pulita!
   * Genera una **Password per le app** di Google (*Account Google → Sicurezza → Verifica in 2 passaggi → Password per le app*) e metti email e password nei segreti GitHub `IMAP_USER` e `IMAP_PASSWORD` (con `IMAP_FOLDER=PC-Radar`).
2. **Imposta una sola volta questi 5 alert verso la tua Gmail:**
   * **Subito.it (Liguria/Savona-Genova, Emilia-Romagna/Bologna, Lombardia/Milano, Piemonte):** ricerche salvate `"5070 ti"`, `"4080 super"`, `"7800x3d"`, `"9800x3d"`, `"blocco am5"` (con notifica email attiva).
   * **eBay (UE, Compralo Subito):** `"rtx 5070 ti"`, `"rtx 4080 super"`.
   * **Idealo.it & Geizhals.eu:** avviso prezzo su RTX 5070 Ti (`< 1.250 €`), 32 GB DDR5-6000 (`< 270 €`), SSD 2 TB NVMe PCIe 4.0 (`< 210 €`).
   * **Keepa:** alert email su Amazon IT/DE/FR/ES (Nuovo + Warehouse) per RTX 5070 Ti (`< 1.250 €`) e kit 32 GB DDR5-6000 (`< 270 €`).

Da quel momento non dovrai più aprire né Gmail né quei siti: l'Hub legge `PC-Radar`, filtra via tutta la spazzatura e manda su Telegram + Dashboard solo ciò che conta.

---

### 4. Integrazione con Meta Muse per Facebook Marketplace (Sola Lettura!)
Puoi creare un **task ricorrente su Meta Muse** (1–2 volte al giorno) usando questo prompt sicuro:

> **Prompt per Meta Muse (copia-incolla):**
> *"Ogni giorno alle 10:00 e alle 19:00 cerca su Facebook Marketplace annunci pubblicati di recente di PC desktop completi o schede video con **RTX 5070 Ti** oppure **RTX 4080 Super**, applicando questi raggi e soglie per zona:*
> *1. **Savona (raggio 55 km: Savonese + Genova)** e **Bologna (raggio 40 km: Bologna, Imola, Crevalcore, Modena — NON Reggio Emilia/Parma/Romagna)**: RTX 5070 Ti PC completo fino a 2.800 € (o sola GPU ≤ 1.380 €), RTX 4080 Super solo affarone (PC ≤ 2.200 € o GPU ≤ 1.050 €).*
> *2. **Milano e prima cintura (raggio 20 km, comodo con mezzi/treno)** e **Basso Piemonte entro 90 km da Savona (Alessandria, Asti, Cuneo/Alba)**: segnala SOLO ottimi affari — RTX 5070 Ti PC completo ≤ 2.500 € (o GPU ≤ 1.300 €), RTX 4080 Super PC ≤ 2.050 € (o GPU ≤ 980 €).*
> *Escludi portatili, RTX 5070 non-Ti, 4070 Ti Super, 4080 non-Super, PC ITX e custom loop. **MODALITÀ SOLA LETTURA: NON scrivere, NON rispondere e NON negoziare MAI con alcun venditore.** Se trovi almeno un annuncio valido, prepara una email dal tuo indirizzo `dariosp@muse.ai` verso `gamerita222@gmail.com` con oggetto `Muse Marketplace` contenente solo l'elenco puntato in questo formato esatto (una riga per annuncio): `- Titolo | Prezzo € | Città | Link Facebook`."*

Quando Muse ti manda l'elenco su app o WhatsApp:
* **Opzione A (1 secondo):** copia l'intero elenco puntato e incollalo nella chat del tuo **Bot Telegram** → il bot splitta ogni riga, la valuta col motore di scoring, la aggiunge alla Dashboard e ti risponde col verdetto!
* **Opzione B:** approva l'invio del riepilogo da Muse alla tua Gmail con etichetta `PC-Radar` → viene ingerito in automatico dall'Hub Email.

---

## 📱 Comandi rapidi del Bot Telegram
*(I comandi vengono processati ad ogni ciclo ogni 20 min, oppure subito lanciando "Run workflow" dall'app GitHub)*

* **Incolla testo/link di qualsiasi annuncio** (o usa `/add testo + link`): valuta e salva in Watchlist.
* `/status`: riepilogo rapido delle migliori piste attive + link Dashboard.
* `/note crevalcore contattato — attesa foto fattura`: aggiorna stato e note di una pista.
* `/archive maranello`: sposta una pista nell'archivio.
* `/help`: elenco comandi.

---

## 💻 Test in locale (Windows Surface) o Self-Hosting su NAS/Docker

```powershell
# Test unitari completi
py -m unittest discover -s tests -v

# Scan live in modalità dry-run (senza inviare Telegram né sporcare state.json)
py -m radar.runner --dry-run --no-telegram --no-email

# Apri la Dashboard in locale sul browser (http://localhost:8000)
py -m http.server -d docs 8000
```

Se preferisci farlo girare su un tuo **NAS / Docker** invece di GitHub Actions, è già pronto il `Dockerfile`:
```bash
docker build -t pc-deal-radar .
docker run -d --name pc-deal-radar --env-file .env -v $(pwd)/data:/app/data -v $(pwd)/docs:/app/docs pc-deal-radar
```
