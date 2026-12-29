#!/usr/bin/env python3
"""Busca as capas dos jogos do dados.json no IGDB e, no que faltar, na Wikipedia.

Roda no GitHub (aba Actions, "Buscar capas"). Gera:
  capas.json             o que o site le
  capas-registro.json    memoria da busca: o que ja foi achado nao e procurado de novo
  capas-conferir.csv     o que ficou sem capa ou com capa duvidosa
  capas-duplicados.csv   nomes da planilha que cairam no mesmo jogo
Para corrigir uma capa na mao, crie capas-manual.csv com as colunas Jogo;Capa
(Capa = link de uma imagem, ou "nenhuma" para usar a arte automatica).
"""
import csv, difflib, json, os, re, sys, threading, time, unicodedata, urllib.error, urllib.parse, urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

IGDB = os.environ.get('IGDB_URL', 'https://api.igdb.com/v4')
TOKEN = os.environ.get('TOKEN_URL', 'https://id.twitch.tv/oauth2/token')
WIKI = os.environ.get('WIKI_URL', 'https://en.wikipedia.org/w/api.php')
CID, SEC = os.environ.get('TWITCH_CLIENT_ID', '').strip(), os.environ.get('TWITCH_CLIENT_SECRET', '').strip()
REFAZER = os.environ.get('REFAZER') == 'true'
VERSAO = 2                 # aumente para procurar tudo de novo no IGDB
LIMITE = time.time() + 48 * 60  # para antes do limite da acao e salva o que achou
AGENTE = 'desafio52jogos/1.0 (https://desafio52jogos.github.io; desafio52jogos@outlook.com)'

# ---------- nomes ----------
def limpo(s):
    return re.sub(r'\s+', ' ', re.sub('[\u2018\u2019\u00b4`]', "'", str(s or ''))).strip()
def sem_acento(s):
    return ''.join(c for c in unicodedata.normalize('NFKD', s) if not '\u0300' <= c <= '\u036f').lower()
def chave(s):  # a mesma regra do site
    return ''.join(c for c in sem_acento(s) if c == '+' or unicodedata.category(c)[0] in 'LN') or s
ROMANO = {r: str(i) for i, r in enumerate('_ _ ii iii iv v vi vii viii ix _ xi xii xiii xiv xv xvi'.split()) if r != '_'}
def palavras(s):
    s = sem_acento(s).replace('&', ' and ').replace("'", '')
    return [ROMANO.get(p, p) for p in re.findall(r'[^\W_]+', s) if p not in ('the', 'a')]
REFEITO = {'remake', 'remaster', 'remastered', 'hd', 'edition', 'definitive'}
def nota(nome, outro):
    a, b = palavras(nome), palavras(outro)
    if not a or not b: return 0
    if ''.join(a) == ''.join(b): return 1
    a2, b2 = [p for p in a if p not in REFEITO], [p for p in b if p not in REFEITO]
    if a2 and ''.join(a2) == ''.join(b2): return .95
    if sorted(p for p in a if p.isdigit()) != sorted(p for p in b if p.isdigit()): return 0
    r = difflib.SequenceMatcher(None, ''.join(a), ''.join(b)).ratio()
    if len(a) > 1 and b[:len(a)] == a and any(p.isdigit() for p in a): r = max(r, .9)  # The Witcher 3 -> The Witcher 3: Wild Hunt
    if len(a) > 1 and set(a) < set(b) and len(b) - len(a) == 1: r = max(r, .9)
    return min(r, .94)
def base(nome):
    s = re.sub(r'\s*[\(\[].*?[\)\]]', '', nome)
    s = re.split(r'\s+DLCs?\b|\s+\+\s+|\s+/\s+|\s+\|\s+', s)[0]
    s = re.sub(r'\s+(1|(19|20)\d\d)$', '', s).strip(' :-')
    return s if len(s) > 2 and s != nome else ''

# ---------- rede ----------
ultimo, trava = 0.0, threading.Lock()
def pede(url, dados=None, cab=None, espera=0.27):
    global ultimo
    for tentativa in range(6):
        with trava: time.sleep(max(0, ultimo + espera - time.time())); ultimo = time.time()
        try:
            q = urllib.request.Request(url, data=dados, headers={'User-Agent': AGENTE, **(cab or {})})
            with urllib.request.urlopen(q, timeout=40) as r: return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or tentativa == 5: raise
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            if tentativa == 5: raise
        time.sleep(2 ** tentativa)

def entra():
    if not CID or not SEC:
        sys.exit('Faltam os segredos TWITCH_CLIENT_ID e TWITCH_CLIENT_SECRET em Settings > Secrets and variables > Actions.')
    corpo = urllib.parse.urlencode({'client_id': CID, 'client_secret': SEC, 'grant_type': 'client_credentials'}).encode()
    try: t = pede(TOKEN, corpo)['access_token']
    except urllib.error.HTTPError as e:
        sys.exit(f'A Twitch recusou o acesso (erro {e.code}). Confira se o Client ID e o Client Secret foram colados inteiros.')
    return {'Client-ID': CID, 'Authorization': 'Bearer ' + t, 'Accept': 'application/json', 'Content-Type': 'text/plain'}

CAMPOS = 'fields name,first_release_date,release_dates.y,alternative_names.name,cover.image_id;'
def procura(nome, cab):
    """Uma busca por vez: dentro de /multiquery o IGDB responde vazio, sem avisar."""
    corpo = 'search "%s"; %s limit 30;' % (re.sub(r'["\\;{}]', ' ', nome).strip(), CAMPOS)
    try: return pede(IGDB + '/games', corpo.encode(), cab)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403): raise
        return [] if e.code == 400 else None
    except Exception: return None
def variantes(nome):
    """O nome como esta, depois sem acento e pontuacao, depois sem "Remake", "HD" etc."""
    v = [nome, ' '.join(re.findall(r"[^\W_]+", sem_acento(nome).replace("'", '')))]
    v.append(' '.join(p for p in v[1].split() if p not in REFEITO)); o = []
    for x in v:
        if x and x.lower() not in [y.lower() for y in o]: o.append(x)
    return o
def acha(nome, ano, cab, eh_base, rapido=False):
    for v in variantes(nome)[:1 if rapido else 3]:
        c = procura(v, cab)
        if c is None: return None  # falha de rede: tenta de novo na proxima rodada
        a = escolhe(nome, ano, c, eh_base)
        if a: return a
    return {}

def anos(c):
    l = [x['y'] for x in c.get('release_dates', []) if isinstance(x, dict) and x.get('y')]
    if c.get('first_release_date'): l.append(time.gmtime(c['first_release_date']).tm_year)
    return l
def escolhe(nome, ano, cand, eh_base=False):
    melhor = None
    for c in cand:
        img = (c.get('cover') or {}).get('image_id')
        if not img: continue
        n = max([nota(nome, c.get('name', ''))] + [nota(nome, x.get('name', '')) for x in c.get('alternative_names', []) if isinstance(x, dict)])
        l = anos(c); perto = bool(ano) and any(abs(y - ano) <= 1 for y in l)
        if n == 1: s = 'certo' if perto else 'ano diferente'
        elif n >= .95 and perto: s = 'certo'
        elif n >= .86 and perto: s = 'nome parecido'
        else: continue
        if eh_base: s = 'jogo base'
        y = min(l, key=lambda y: abs(y - ano)) if l and ano else (l[0] if l else 0)
        peso = (perto, n, nota(nome, c.get('name', '')), -abs(y - ano) if y and ano else -99)
        if not melhor or peso > melhor[0]: melhor = (peso, dict(s=s, i=img, g=c['id'], m=c.get('name', ''), y=y))
    return melhor and melhor[1]

def wiki(faltam):
    """So aceita paginas descritas como video game, para nao trazer serie de TV nem manga."""
    achou = {}
    for modelo in ('{n}', '{n} (video game)', '{n} ({a} video game)'):
        l = [k for k in faltam if k not in achou and not re.search(r'[|#<>\[\]{}]', faltam[k][0])]
        for p in range(0, len(l), 50):
            t = {modelo.format(n=faltam[k][0], a=faltam[k][1]): k for k in l[p:p + 50]}
            q = dict(action='query', format='json', formatversion='2', redirects='1', prop='pageimages|description', piprop='thumbnail', pithumbsize='300', pilicense='any', pilimit='50', titles='|'.join(t))
            try: r = pede(WIKI, urllib.parse.urlencode(q).encode(), espera=1).get('query', {})
            except Exception as e: print('  Wikipedia falhou:', e); continue
            vai = {x['from']: x['to'] for x in r.get('normalized', []) + r.get('redirects', [])}
            pg = {x['title']: x for x in r.get('pages', [])}
            for tit, k in t.items():
                for _ in range(3): tit = vai.get(tit, tit)
                x = pg.get(tit, {}); d = x.get('description', '').lower(); img = x.get('thumbnail', {}).get('source', '').split('?')[0]
                if not img.startswith('https://') or not re.search(r'(video|arcade) game', d) or 'series' in d: continue
                y = re.search(r'\b(19|20)\d\d\b', d); y = int(y[0]) if y else 0
                if y and faltam[k][1] and abs(y - faltam[k][1]) > 1: continue
                achou[k] = dict(s='Wikipedia', i=img, g=0, m=tit, y=y)
    return achou

# ---------- arquivos ----------
def abre(n, padrao):
    try:
        with open(n, encoding='utf-8') as f: return json.load(f)
    except FileNotFoundError: return padrao
def grava(n, d):
    with open(n, 'w', encoding='utf-8') as f: f.write('{\n' + ',\n'.join(json.dumps(k, ensure_ascii=False) + ':' + json.dumps(v, ensure_ascii=False, separators=(',', ':')) for k, v in sorted(d.items())) + '\n}\n')
def tabela(n, cab, linhas):
    with open(n, 'w', encoding='utf-8-sig', newline='') as f: w = csv.writer(f, delimiter=';'); w.writerow(cab); w.writerows(linhas)
def manual():
    if not os.path.exists('capas-manual.csv'): return {}
    b = open('capas-manual.csv', 'rb').read()
    try: t = b.decode('utf-8-sig')
    except UnicodeDecodeError: t = b.decode('cp1252')
    o = {}
    for l in csv.reader(t.splitlines(), delimiter=';' if ';' in t.split('\n')[0] else ','):
        if len(l) > 1 and (l[1].strip().startswith('https://') or l[1].strip().lower() == 'nenhuma'):
            o[chave(limpo(l[0]))] = '' if l[1].strip().lower() == 'nenhuma' else l[1].strip()
    return o

ADULTO = re.compile(r'hentai|\bmilfs?\b|erotic|femboy|\bnudes?\b|\bsexts?\b|\bxxx\b', re.I)
def adulto(k, r, jogos, vezes):  # jogo muito zerado com o tema marcado no IGDB (RPG grande, por exemplo) mantem a capa
    return bool(ADULTO.search(jogos[k][0]) or (r.get('x') and vezes[k] < 3))
def marca_adultos(reg, jogos, cab):
    ids = sorted({r['g'] for k, r in reg.items() if k in jogos and r.get('g') and 'x' not in r}); sim, vistos = set(), set()
    for p in range(0, len(ids), 400):
        b = ids[p:p + 400]
        try: sim |= {x['id'] for x in pede(IGDB + '/games', f"fields id; where id = ({','.join(map(str, b))}) & themes = (42); limit 500;".encode(), cab)}; vistos |= set(b)
        except Exception as e: print('  Nao consegui verificar os jogos adultos:', e)
    for r in reg.values():
        if r.get('g') in vistos: r['x'] = int(r['g'] in sim)
def salva(reg, jogos, vezes, man):
    grava('capas-registro.json', reg)
    cap = {k: r['i'] for k, r in reg.items() if k in jogos and r.get('i') and not adulto(k, r, jogos, vezes)}
    cap.update({k: v for k, v in man.items() if k in jogos}); cap = {k: v for k, v in cap.items() if v}
    grava('capas.json', cap)
    sit = lambda k: 'adulto, sem capa de proposito' if adulto(k, reg[k], jogos, vezes) else reg[k]['s']
    def link(i): return '' if not i else i if i.startswith('http') else f'https://images.igdb.com/igdb/image/upload/t_cover_big/{i}.jpg'
    du = sorted((k for k in jogos if k not in man and k in reg and sit(k) != 'certo'), key=lambda k: (reg[k]['s'] != 'sem capa', reg[k]['s'], -vezes[k], k))
    tabela('capas-conferir.csv', ['Jogo', 'Lancamento', 'Registros', 'Situacao', 'Capa usada', 'Ano da capa', 'Link'], [[*jogos[k], vezes[k], sit(k), reg[k].get('m', ''), reg[k].get('y') or '', link(reg[k].get('i'))] for k in du])
    g = defaultdict(list)
    for k in jogos:
        r = reg.get(k, {})
        if r.get('g') and r['s'] in ('certo', 'nome parecido'): g[r['g']].append(k)
    tabela('capas-duplicados.csv', ['Jogo no IGDB', 'Nomes na planilha'], [[reg[l[0]]['m'], *[f'{jogos[k][0]} ({vezes[k]})' for k in sorted(l, key=lambda k: -vezes[k])]] for l in g.values() if len(l) > 1])
    return cap

def main():
    nomes, dt, vezes = defaultdict(Counter), defaultdict(Counter), Counter()
    troca = abre('nomes.json', {})  # nomes unidos ou separados, a mesma lista que o site usa
    for r in json.load(open('dados.json', encoding='utf-8'))['jogos']:
        n = limpo(r[0]); k = chave(n)
        if not n: continue
        n = troca.get(f'{k}|{str(r[4])[:4]}') or troca.get(k) or n
        k = chave(n); nomes[k][n] += 1; vezes[k] += 1
        if re.match(r'(19|20)\d\d', str(r[4])): dt[k][int(str(r[4])[:4])] += 1
    jogos = {k: (c.most_common(1)[0][0], dt[k].most_common(1)[0][0] if dt[k] else 0) for k, c in nomes.items()}
    man, reg = manual(), abre('capas-registro.json', {})
    def falta(k):
        r = reg.get(k)
        return k not in man and (not r or r.get('a') != jogos[k][1] or r.get('v') != VERSAO or (REFAZER and r['s'] == 'sem capa'))
    fila = sorted((k for k in jogos if falta(k)), key=lambda k: (bool(reg.get(k, {}).get('i')), -vezes[k]))  # sem capa primeiro
    print(f'{len(jogos)} jogos na planilha, {len(fila)} para procurar.', flush=True)
    cab = entra() if fila or any(r.get('g') and 'x' not in r for r in reg.values()) else None
    if fila:
        if not procura('Hades', cab): sys.exit('O IGDB respondeu vazio ate para "Hades". A consulta precisa ser revista.')
        def passada(l, nome_de, eh_base):
            for p in range(0, len(l), 40):
                if time.time() > LIMITE: print('Tempo no fim: o resto fica para a proxima rodada.'); return
                b = l[p:p + 40]
                with ThreadPoolExecutor(4) as ex: res = list(ex.map(lambda k: acha(nome_de(k), jogos[k][1], cab, eh_base, bool(reg.get(k, {}).get('i'))), b))
                for k, a in zip(b, res):
                    if a: reg[k] = dict(a, a=jogos[k][1], v=VERSAO)
                    elif a == {} and not eh_base:
                        velho = reg.get(k, {})  # o que a Wikipedia ja tinha achado continua valendo
                        reg[k] = dict(velho if velho.get('i') and velho.get('a') == jogos[k][1] else dict(s='sem capa'), a=jogos[k][1], v=VERSAO)
                    elif a is None: reg.setdefault(k, dict(s='sem capa', a=-1))
                if p % 400 == 0: print(f'  {p + len(b)} de {len(l)}', flush=True); salva(reg, jogos, vezes, man)
        passada(fila, lambda k: jogos[k][0], False)
        resto = [k for k in fila if reg.get(k, {}).get('s') == 'sem capa' and base(jogos[k][0])]
        print(f'Segunda tentativa, pelo jogo base: {len(resto)}', flush=True); passada(resto, lambda k: base(jogos[k][0]), True)
        resto = {k: jogos[k] for k in fila if reg.get(k, {}).get('s') == 'sem capa'}
        print(f'Terceira tentativa, na Wikipedia: {len(resto)}', flush=True)
        for k, a in wiki(resto).items(): reg[k] = dict(a, a=jogos[k][1], v=VERSAO)
    if cab: marca_adultos(reg, jogos, cab)
    cap = salva(reg, jogos, vezes, man)
    print('Adultos sem capa:', sum(adulto(k, reg[k], jogos, vezes) for k in jogos if k in reg))
    c = Counter(reg.get(k, {}).get('s', 'manual') for k in jogos)
    t = f'{len(cap)} de {len(jogos)} jogos com capa ({100 * len(cap) / max(1, len(jogos)):.0f}%). ' + ', '.join(f'{s}: {n}' for s, n in c.most_common())
    print(t)
    if os.environ.get('GITHUB_STEP_SUMMARY'): open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8').write(t + '\n')

if __name__ == '__main__': main()
