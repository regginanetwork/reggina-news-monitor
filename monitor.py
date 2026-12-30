import calendar
import feedparser
import html
import re
import requests
from bs4 import BeautifulSoup
import json
import os
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

TELEGRAM_TOKEN = os.environ.get('TELEGRAM_TOKEN')
TELEGRAM_CHAT_ID = os.environ.get('TELEGRAM_CHAT_ID')

# Avvio automatico del post WhatsApp con le formazioni ufficiali.
# Il token (segreto RN_DISPATCH_TOKEN) deve avere il permesso "Actions: write" sul repository del post.
RN_DISPATCH_TOKEN = os.environ.get('RN_DISPATCH_TOKEN')
WHATSAPP_REPO = 'regginanetwork/rn-whatsapp'
WHATSAPP_WORKFLOW_FORMAZIONI = 'pubblica-formazioni.yml'
WHATSAPP_WORKFLOW_CONVOCATI = 'salva-convocati.yml'
WHATSAPP_WORKFLOW_COMUNICATO = 'pubblica-comunicato.yml'
WHATSAPP_REF = 'main'
FORMAZIONI_SOURCE = 'Reggina Ufficiale'
FORMAZIONI_TITLE_RE = re.compile(r',\s*le formazioni ufficiali', re.IGNORECASE)
# "Nissa-Reggina, i convocati di mister Marchionni"
CONVOCATI_TITLE_RE = re.compile(r'^[^,]+-[^,]+,\s*i convocati', re.IGNORECASE)
# Il post parte solo se l'articolo è stato pubblicato da poco (le formazioni escono circa 1 ora prima del fischio)
FORMAZIONI_MAX_AGE_MINUTES = 180
# I convocati escono il giorno prima: li salvo se l'articolo ha meno di 24 ore
CONVOCATI_MAX_AGE_MINUTES = 24 * 60
# Comunicati di mercato (chi arriva e chi va via). Il titolo non basta ("Comunicato Marco Baldan"):
# si guarda la formula con cui il club apre il testo, ad esempio
# "AS Reggina 1914 comunica la cessione a titolo definitivo ... del calciatore ...".
MERCATO_RE = re.compile(
    r'^(?:la |l\W)?(?:a\.?s\.? )?reggina(?: 1914)? (?:comunica|annuncia|rende noto)\b.{0,120}?'
    r'(?:acquisi|tesserament|tesserato|cession|cedut|prestito|titolo temporaneo|trasferiment'
    r'|risolto|risoluzione|rescission|svincol)'
    r'.{0,140}?\b(?:calciator|giocator|portier|difensor|centrocampist|attaccant|terzin|estern)',
    re.IGNORECASE
)
# Restano fuori i rinnovi, le giovanili e lo staff
MERCATO_ESCLUSI_RE = re.compile(
    r'rinnov|prolunga|nuovo contratto|settore giovanile|juniores|under \d|allenator|direttore', re.IGNORECASE
)
MERCATO_MAX_AGE_MINUTES = 180

RSS_FEEDS = [
    {
        'source': 'TuttoReggina',
        'url': 'https://www.tuttoreggina.com/rss',
        'filter': False
    },
    {
        'source': 'Il Dispaccio',
        'url': 'https://ildispaccio.it/tag/reggina/feed/',
        'filter': False
    },
    {
        'source': 'Pedullà',
        'url': 'https://www.alfredopedulla.com/squadre/reggina/feed/',
        'filter': False
    },
    {
        'source': 'Il Reggino',
        # feed di tutto il sito (il vecchio feed del tag Reggina non esiste più)
        'url': 'https://www.ilreggino.it/sitemaps/reggino/rss',
        'filter': 'generale'
    },
    {
        'source': 'Il Tifoso Reggino',
        'url': 'https://iltifosoreggino.it/category/calcio/reggina/feed/',
        'filter': False
    },
    {
        'source': 'SerieD24',
        'url': 'https://www.seried24.com/rss',
        'filter': True
    },
    {
        'source': 'Reggina Ufficiale',
        'url': 'https://www.reggina1914.it/feed/',
        'filter': False
    },
    # Il Calcio Calabrese, feed della sola sezione Reggina.
    # max_age_hours: gli articoli più vecchi si segnano come visti senza inviarli
    # (evita che al primo passaggio arrivino tutti insieme quelli già pubblicati).
    {
        'source': 'Il Calcio Calabrese',
        'url': 'https://www.ilcalciocalabrese.it/rss/?section=18',
        'filter': False,
        'max_age_hours': 48
    },
    # Gazzetta del Sud, edizione di Reggio: feed generale, filtrato da is_reggina_generale().
    {
        'source': 'Gazzetta del Sud',
        'url': 'https://feedpress.me/gsud_hp_reggio',
        'filter': 'generale',
        'max_age_hours': 48
    },
    # Nuova fonte: news redazionali LND Serie D
    {
        'source': 'LND Serie D',
        'url': 'https://lnd.it/news/seried/feed/',
        'filter': False
    },
]

KEYWORDS = ['reggina']

# CityNow non ha più un feed RSS utilizzabile: gli articoli si leggono dalla pagina del tag.
CITYNOW_SOURCE = 'CityNow'
CITYNOW_TAG_URL = 'https://www.citynow.it/tag/reggina/'
CITYNOW_PREFIX = 'https://www.citynow.it/'
# Sotto la lista degli articoli la pagina ha altri blocchi con titoli ("Consigliati", "Ultime notizie"):
# gli articoli veri si riconoscono perché subito dopo il titolo c'è la data, ad esempio "14 Novembre 2026".
CITYNOW_DATE_RE = re.compile(r'^\d{1,2}\s+[A-Za-zÀ-ÿ]+\s+\d{4}$')
CITYNOW_MAX_ARTICLES = 15

SEEN_FILE = 'seen_articles.json'
LND_COMUNICATI_URL = 'https://lnd.it/seried/comunicati/'

# Registro degli articoli inviati su Telegram, usato per la sintesi serale.
# Contiene solo gli articoli inviati (mai i comunicati LND in PDF). Si tengono gli ultimi 14 giorni.
LOG_FILE = 'articoli_log.json'
LOG_DAYS = 14
LOG_SUMMARY_MAX_CHARS = 300
# Fonti che arrivano su Telegram ma non devono entrare nella sintesi serale
# (Gazzetta del Sud: il sito non consente la lettura automatica degli articoli)
LOG_EXCLUDED_SOURCES = {'LND Serie D', 'Gazzetta del Sud'}
ROME = ZoneInfo('Europe/Rome')

# Avviso su Telegram se una fonte non restituisce nessun articolo per più di HEALTH_DAYS giorni.
# Il file contiene solo le fonti che in questo momento non danno articoli.
HEALTH_FILE = 'stato_fonti.json'
HEALTH_DAYS = 3
# Fonti per cui non si vuole l'avviso
HEALTH_EXCLUDED_SOURCES = {'LND Comunicati', 'LND Serie D', 'Reggina Ufficiale'}
# Articoli trovati in questa esecuzione, fonte per fonte
source_counts = {}


def _clean_summary(text):
    """Toglie i tag HTML e accorcia l'estratto del feed."""
    if not text:
        return ''
    text = re.sub(r'<[^>]+>', ' ', html.unescape(text))
    text = re.sub(r'\s+', ' ', text).strip()
    if len(text) > LOG_SUMMARY_MAX_CHARS:
        text = text[:LOG_SUMMARY_MAX_CHARS].rsplit(' ', 1)[0] + '…'
    return text


def log_article(source, title, link, summary='', published_parsed=None):
    """Aggiunge un articolo inviato al registro per la sintesi serale. Non deve mai bloccare il bot."""
    if source in LOG_EXCLUDED_SOURCES:
        return
    try:
        now = datetime.now(ROME)
        entries = []
        if os.path.exists(LOG_FILE):
            with open(LOG_FILE, 'r', encoding='utf-8') as f:
                entries = json.load(f)
        limite = (now - timedelta(days=LOG_DAYS)).isoformat()
        entries = [e for e in entries if e.get('sent_at', '') >= limite]
        def _norm(u):
            return (u or '').replace('://m.tuttoreggina.com/', '://www.tuttoreggina.com/')
        if any(_norm(e.get('link')) == _norm(link) for e in entries):
            return
        published = ''
        if published_parsed:
            published = datetime.fromtimestamp(
                calendar.timegm(published_parsed), ROME
            ).isoformat(timespec='minutes')
        entries.append({
            'sent_at': now.isoformat(timespec='seconds'),
            'giorno': now.strftime('%Y-%m-%d'),
            'source': source,
            'title': title,
            'link': link,
            'summary': _clean_summary(summary),
            'published': published,
        })
        with open(LOG_FILE, 'w', encoding='utf-8') as f:
            json.dump(entries, f, ensure_ascii=False, indent=1)
    except Exception as e:
        print(f"Errore registro articoli: {e}")


# Il feed di TuttoReggina riporta lo stesso articolo a volte con indirizzo www e a volte con indirizzo m.:
# senza questa regola il bot li considera due articoli diversi e li manda due volte.
TMW_ID_RE = re.compile(
    r'^https?://(?:www|m)\.(tuttoreggina\.com|ilcalciocalabrese\.it)/(\?action=read&idnotizia=\d+)$'
)


def id_variants(article_id):
    """Restituisce tutti gli identificatori che indicano lo stesso articolo."""
    m = TMW_ID_RE.match(article_id)
    if not m:
        return {article_id}
    domain, tail = m.groups()
    return {f'https://www.{domain}/{tail}', f'https://m.{domain}/{tail}'}


def load_seen():
    if os.path.exists(SEEN_FILE):
        with open(SEEN_FILE, 'r') as f:
            return set(json.load(f))
    return set()


def save_seen(seen):
    with open(SEEN_FILE, 'w') as f:
        json.dump(list(seen), f, indent=2)


def is_relevant(entry):
    text = (
        entry.get('title', '') + ' ' +
        entry.get('summary', '') + ' ' +
        entry.get('link', '')
    ).lower()
    return any(kw in text for kw in KEYWORDS)


# "Reggina" con la maiuscola, per non prendere l'aggettivo ("la provincia reggina").
REGGINA_RE = re.compile(r'\bReggina\b')


def is_reggina_generale(entry):
    """Per i feed di tutto il sito. Sezioni calcio e sport: basta "reggina" nel titolo, nell'estratto
    o nell'indirizzo. Altre sezioni: passa solo se il titolo contiene "Reggina" con la maiuscola."""
    link = entry.get('link', '')
    if any(sezione in link for sezione in ('/calcio/', '/sport/', '/reggina/')):
        return is_relevant(entry)
    return bool(REGGINA_RE.search(entry.get('title', '')))


def send_telegram(message):
    url = f'https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage'
    try:
        requests.post(url, data={
            'chat_id': TELEGRAM_CHAT_ID,
            'text': message,
            'parse_mode': 'HTML',
            'disable_web_page_preview': False
        })
    except Exception as e:
        print(f"Errore Telegram: {e}")


def is_lineup_article(source, entry):
    """True solo per l'articolo "<partita>, le formazioni ufficiali" del sito ufficiale della Reggina."""
    if source != FORMAZIONI_SOURCE:
        return False
    if 'reggina1914.it' not in entry.get('link', ''):
        return False
    return bool(FORMAZIONI_TITLE_RE.search(entry.get('title', '')))


def is_convocati_article(source, entry):
    """True solo per l'articolo "<partita>, i convocati ..." del sito ufficiale della Reggina."""
    if source != FORMAZIONI_SOURCE:
        return False
    if 'reggina1914.it' not in entry.get('link', ''):
        return False
    return bool(CONVOCATI_TITLE_RE.search(entry.get('title', '')))


def is_mercato_article(source, entry):
    """True solo per i comunicati del sito ufficiale su un calciatore della prima squadra che arriva o va via."""
    if source != FORMAZIONI_SOURCE:
        return False
    if 'reggina1914.it' not in entry.get('link', ''):
        return False
    inizio = _clean_summary(entry.get('summary', ''))
    formula = MERCATO_RE.search(inizio)
    if not formula:
        return False
    # le esclusioni valgono per il titolo e per la formula, non per il resto del testo
    # (un nuovo acquisto può essere "cresciuto nel settore giovanile")
    return not MERCATO_ESCLUSI_RE.search(entry.get('title', '') + ' ' + formula.group(0))


def is_recent(entry, max_minutes):
    """True se l'articolo è stato pubblicato negli ultimi max_minutes minuti (data del feed, in UTC)."""
    published = entry.get('published_parsed') or entry.get('updated_parsed')
    if not published:
        return False
    age_seconds = time.time() - calendar.timegm(published)
    # piccola tolleranza (5 minuti) per differenze di orologio
    return -300 <= age_seconds <= max_minutes * 60


def trigger_workflow(workflow, input_name, link, title, label):
    """Avvia su GitHub un workflow del repository del post WhatsApp, passandogli l'indirizzo dell'articolo.
    In caso di problemi avvisa su Telegram."""
    safe_title = html.escape(title)
    if not RN_DISPATCH_TOKEN:
        print("RN_DISPATCH_TOKEN non impostato: " + label + " non avviato.")
        send_telegram(
            f"⚠️ <b>{label} non avviato</b>\n\n{safe_title}\n\n"
            "Manca il token per avviare il workflow su GitHub."
        )
        return False

    url = (
        f'https://api.github.com/repos/{WHATSAPP_REPO}'
        f'/actions/workflows/{workflow}/dispatches'
    )
    try:
        response = requests.post(
            url,
            headers={
                'Accept': 'application/vnd.github+json',
                'Authorization': f'Bearer {RN_DISPATCH_TOKEN}',
                'X-GitHub-Api-Version': '2022-11-28',
            },
            json={'ref': WHATSAPP_REF, 'inputs': {input_name: link}},
            timeout=20,
        )
        if 200 <= response.status_code < 300:
            print(f"{label} avviato per: {title}")
            return True
        print(f"Avvio di '{label}' fallito (HTTP {response.status_code}).")
        send_telegram(
            f"⚠️ <b>{label} non avviato</b>\n\n{safe_title}\n\n"
            f"GitHub ha risposto con errore {response.status_code}."
        )
    except Exception as e:
        print(f"Errore avvio '{label}': {e}")
        send_telegram(
            f"⚠️ <b>{label} non avviato</b>\n\n{safe_title}\n\n"
            "Errore di connessione a GitHub."
        )
    return False


def check_health(counts):
    """Annota da quando una fonte non dà articoli e avvisa una sola volta dopo HEALTH_DAYS giorni.
    Quando la fonte torna a funzionare l'annotazione si cancella. Non deve mai bloccare il bot."""
    try:
        now = datetime.now(ROME)
        stato = {}
        if os.path.exists(HEALTH_FILE):
            with open(HEALTH_FILE, 'r', encoding='utf-8') as f:
                stato = json.load(f)
        nuovo = {}
        for source, count in counts.items():
            if count or source in HEALTH_EXCLUDED_SOURCES:
                continue
            voce = dict(stato.get(source) or {'dal': now.isoformat(timespec='seconds'), 'avvisato': False})
            if not voce['avvisato'] and now - datetime.fromisoformat(voce['dal']) > timedelta(days=HEALTH_DAYS):
                dal = datetime.fromisoformat(voce['dal']).strftime('%d/%m/%Y')
                send_telegram(
                    f"⚠️ <b>{source}: nessun articolo da più di {HEALTH_DAYS} giorni</b>\n\n"
                    f"La fonte non restituisce articoli dal {dal}. Controllare l'indirizzo."
                )
                voce['avvisato'] = True
            nuovo[source] = voce
        if nuovo != stato:
            with open(HEALTH_FILE, 'w', encoding='utf-8') as f:
                json.dump(nuovo, f, ensure_ascii=False, indent=1)
    except Exception as e:
        print(f"Errore controllo fonti: {e}")


def check_feeds(seen, is_first_run):
    new_seen = set()

    for feed_config in RSS_FEEDS:
        source = feed_config['source']
        url = feed_config['url']
        do_filter = feed_config['filter']
        source_counts[source] = 0

        try:
            feed = feedparser.parse(url)
            source_counts[source] = len(feed.entries)
            print(f"{source}: trovati {len(feed.entries)} articoli nel feed")

            for entry in feed.entries[:15]:
                article_id = entry.get('id') or entry.get('link')
                if not article_id:
                    continue
                variants = id_variants(article_id)
                if variants & seen or variants & new_seen:
                    continue

                new_seen |= variants

                if is_first_run:
                    continue

                relevant = is_reggina_generale if do_filter == 'generale' else is_relevant
                if do_filter and not relevant(entry):
                    continue

                max_age = feed_config.get('max_age_hours')
                if max_age and not is_recent(entry, max_age * 60):
                    continue

                title = entry.get('title', 'Nessun titolo')
                link = entry.get('link', '')
                if do_filter == 'generale':
                    link = link.split('?utm_')[0]  # toglie i codici di tracciamento
                message = f"📰 <b>{source}</b>\n\n{title}\n\n{link}"
                send_telegram(message)
                print(f"Inviato: {title}")
                log_article(
                    source, title, link,
                    entry.get('summary', ''),
                    entry.get('published_parsed') or entry.get('updated_parsed'),
                )

                # Formazioni ufficiali: avvia il post sul canale WhatsApp
                if is_lineup_article(source, entry):
                    if is_recent(entry, FORMAZIONI_MAX_AGE_MINUTES):
                        trigger_workflow(
                            WHATSAPP_WORKFLOW_FORMAZIONI, 'url_formazioni', link, title, 'Post WhatsApp'
                        )
                    else:
                        print(f"Formazioni non recenti, post WhatsApp non avviato: {title}")
                # Convocati: avvia il salvataggio dell'elenco, che servirà al post delle formazioni
                elif is_convocati_article(source, entry):
                    if is_recent(entry, CONVOCATI_MAX_AGE_MINUTES):
                        trigger_workflow(
                            WHATSAPP_WORKFLOW_CONVOCATI, 'url_convocati', link, title, 'Salvataggio dei convocati'
                        )
                    else:
                        print(f"Convocati non recenti, salvataggio non avviato: {title}")
                # Arrivi e partenze: avvia la pubblicazione del comunicato sul canale WhatsApp
                elif is_mercato_article(source, entry):
                    if is_recent(entry, MERCATO_MAX_AGE_MINUTES):
                        trigger_workflow(
                            WHATSAPP_WORKFLOW_COMUNICATO, 'url_comunicato', link, title, 'Post del comunicato'
                        )
                    else:
                        print(f"Comunicato di mercato non recente, post non avviato: {title}")

        except Exception as e:
            print(f"Errore con {source}: {e}")

    return new_seen


def fetch_citynow():
    """Legge gli articoli dalla pagina del tag Reggina di CityNow.
    Restituisce una lista di dizionari {'id', 'title', 'link'}, dal più recente al meno recente."""
    headers = {'User-Agent': 'Mozilla/5.0 (compatible; RegginaNewsMonitor/1.0)'}
    response = requests.get(CITYNOW_TAG_URL, headers=headers, timeout=20)
    response.raise_for_status()
    soup = BeautifulSoup(response.text, 'html.parser')

    articoli = []
    visti = set()
    for h2 in soup.find_all('h2'):
        # Nella pagina di CityNow il titolo sta dentro il link: <a href="..."><h2>titolo</h2></a>
        a = h2.find_parent('a', href=True) or h2.find('a', href=True)
        if not a:
            continue
        link = a['href'].strip()
        if not link.startswith(CITYNOW_PREFIX) or link in visti:
            continue
        titolo = h2.get_text(' ', strip=True)
        # il primo testo dopo il titolo deve essere la data; altrimenti è un blocco laterale
        # (si parte dall'ultimo elemento contenuto nel link, altrimenti la ricerca ritroverebbe il titolo stesso)
        fine = a
        while getattr(fine, 'contents', None):
            fine = fine.contents[-1]
        dopo = fine.find_next(string=lambda s: s and s.strip())
        if not dopo or not CITYNOW_DATE_RE.match(dopo.strip()):
            continue
        visti.add(link)
        articoli.append({'id': link, 'title': titolo, 'link': link})
        if len(articoli) >= CITYNOW_MAX_ARTICLES:
            break
    return articoli


def citynow_needs_baseline(seen):
    """True se tra gli articoli già visti non ce n'è nessuno nel formato usato dalla pagina del tag.
    Vecchio feed RSS: identificatori '?p=123456'. Pagina del tag: indirizzo completo dell'articolo.
    Al primo passaggio gli articoli si salvano senza inviarli, per non rimandare su Telegram
    gli articoli già inviati con il vecchio feed."""
    for x in seen:
        if x.startswith(CITYNOW_PREFIX) and '?' not in x:
            return False
    return True


def check_citynow(seen, is_first_run):
    new_seen = set()
    source_counts[CITYNOW_SOURCE] = 0
    try:
        articoli = fetch_citynow()
        source_counts[CITYNOW_SOURCE] = len(articoli)
        print(f"{CITYNOW_SOURCE}: trovati {len(articoli)} articoli nella pagina")
        if not articoli:
            # Se succede, la struttura della pagina è cambiata: l'errore compare nel log dell'esecuzione
            print(f"ATTENZIONE {CITYNOW_SOURCE}: nessun articolo riconosciuto, controllare la struttura della pagina")
            return new_seen

        baseline = is_first_run or citynow_needs_baseline(seen)
        if baseline and not is_first_run:
            print(f"{CITYNOW_SOURCE}: primo passaggio con la pagina del tag, salvo gli articoli senza inviarli.")

        # dal meno recente al più recente, così su Telegram arrivano in ordine cronologico
        for articolo in reversed(articoli):
            if articolo['id'] in seen:
                continue
            new_seen.add(articolo['id'])
            if baseline:
                continue
            message = f"📰 <b>{CITYNOW_SOURCE}</b>\n\n{articolo['title']}\n\n{articolo['link']}"
            send_telegram(message)
            print(f"Inviato: {articolo['title']}")
            log_article(CITYNOW_SOURCE, articolo['title'], articolo['link'])
    except Exception as e:
        print(f"Errore con {CITYNOW_SOURCE}: {e}")
    return new_seen


def check_lnd_comunicati(seen, is_first_run):
    """
    Monitora i comunicati ufficiali LND Serie D.
    Non hanno feed RSS: la pagina viene scaricata e analizzata per estrarre
    titolo, numero C.U. e link al PDF di ogni comunicato.
    L'ID usato per il tracciamento è il link diretto al PDF.
    """
    new_seen = set()
    source_counts['LND Comunicati'] = 0

    try:
        headers = {'User-Agent': 'Mozilla/5.0 (compatible; RegginaNewsMonitor/1.0)'}
        response = requests.get(LND_COMUNICATI_URL, headers=headers, timeout=15)
        response.raise_for_status()

        soup = BeautifulSoup(response.text, 'html.parser')

        # I comunicati sono link diretti a PDF su comunicati.lnd.it
        comunicati = []
        for a in soup.find_all('a', href=True):
            href = a['href']
            if 'comunicati.lnd.it' in href and href.endswith('.pdf'):
                # Il testo del titolo è nel nodo adiacente, cerchiamo il
                # contenitore più vicino che includa sia il link che il titolo
                container = a.find_parent()
                title_text = ''
                if container:
                    # Cerca testo nel contenitore escludendo il testo del link
                    siblings = list(container.strings)
                    title_text = ' '.join(s.strip() for s in siblings if s.strip())
                    # Rimuove "Scarica" che è il testo del link stesso
                    title_text = title_text.replace('Scarica', '').strip()

                comunicati.append({
                    'id': href,
                    'title': title_text if title_text else 'Comunicato ufficiale LND',
                    'link': href
                })

        source_counts['LND Comunicati'] = len(comunicati)
        print(f"LND Comunicati: trovati {len(comunicati)} comunicati")

        for comunicato in comunicati:
            doc_id = comunicato['id']
            if doc_id in seen:
                continue

            new_seen.add(doc_id)

            if is_first_run:
                continue

            # Prova a estrarre il numero C.U. dal nome del file o dal titolo
            title = comunicato['title']
            link = comunicato['link']
            message = f"📋 <b>LND Comunicati Ufficiali</b>\n\n{title}\n\n{link}"
            send_telegram(message)
            print(f"Inviato comunicato: {title}")

    except Exception as e:
        print(f"Errore LND Comunicati: {e}")

    return new_seen


def check_all():
    seen = load_seen()
    is_first_run = len(seen) == 0

    if is_first_run:
        print("Primo avvio: salvo gli articoli esistenti senza inviarli.")

    new_seen = set(seen)

    new_seen |= check_feeds(seen, is_first_run)
    new_seen |= check_citynow(seen, is_first_run)
    new_seen |= check_lnd_comunicati(seen, is_first_run)

    save_seen(new_seen)
    check_health(source_counts)
    print(f"Articoli/comunicati totali tracciati: {len(new_seen)}")


if __name__ == '__main__':
    check_all()
