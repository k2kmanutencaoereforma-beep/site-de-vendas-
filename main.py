import os, re, secrets, hashlib, sqlite3, unicodedata
from datetime import date, datetime, timedelta, timezone
from html import escape as E
import jwt, httpx
from fastapi import FastAPI, Depends, HTTPException, Header, Request
from fastapi.responses import HTMLResponse, Response

PASTA = os.path.dirname(os.path.abspath(__file__))   # funciona de qualquer diretório, em qualquer sistema
try:  # lê o arquivo .env (se existir), sem depender de bibliotecas extras
    for _l in open(os.path.join(PASTA, ".env"), encoding="utf-8"):
        _l = _l.strip()
        if _l and not _l.startswith("#") and "=" in _l:
            _k, _v = _l.split("=", 1); os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))
except FileNotFoundError:
    pass

SECRET = os.getenv("JWT_SECRET", "troque-este-segredo")
GKEY = os.getenv("GOOGLE_API_KEY")                 # Google Places API (New)
HOOK = os.getenv("WEBHOOK_SECRET", "troque-webhook")
BASE = os.getenv("BASE_URL", "http://localhost:8000")
ROOT = os.getenv("ROOT_DOMAIN", "").lower()          # ex.: k2kleadsite.com.br -> cada site em slug.k2kleadsite.com.br
RESERVED = {"www", "painel", "app", "api"}
PANEL = f"https://painel.{ROOT}" if ROOT else BASE   # o painel fica em painel.SEU-DOMINIO; a raiz mostra a página de vendas
LIMITS = {"starter": 10, "pro": 10**6}              # buscas/sites por dia nos planos pagos
PLANOS = {"teste", "starter", "pro"}
TESTE_MIN = 10                                      # duração do teste grátis (minutos)
TESTE_LIM = {"search": 1, "site": 3}                # total no teste: 1 busca e até 3 sites
PRICES = {"starter": 97.00, "pro": 599.99}         # R$ por 30 dias (deve ser igual ao da página de vendas)
DIAS = 30
MP_TOKEN = os.getenv("MP_ACCESS_TOKEN")             # Access Token de produção do Mercado Pago

app = FastAPI(title="K2K LEADSITE")
db = sqlite3.connect(os.getenv("DB_PATH", os.path.join(PASTA, "data.db")), check_same_thread=False)  # em produção aponte para um disco persistente
db.row_factory = sqlite3.Row
db.executescript("""
create table if not exists users(id integer primary key, email text unique, pw text, plan text default 'teste', plan_until text, trial_until text);
create table if not exists leads(id integer primary key, user_id int, name, niche, city, addr, phone, status default 'novo', demo int default 0);
create table if not exists sites(id integer primary key, lead_id int unique, user_id int, slug text unique, template int, locked int default 1);
create table if not exists usage(user_id int, day text, kind text, n int default 0, primary key(user_id, day, kind));
create table if not exists payments(id text primary key, user_id int, plan text, valor real, em text);
create table if not exists pending(email text primary key, plan text);
""")

def q(sql, *a): return db.execute(sql, a)
for _c in ("plan_until", "trial_until"):   # bancos antigos
    try: q(f"alter table users add column {_c} text"); db.commit()
    except Exception: pass

def hpw(p, salt=None):
    salt = salt or secrets.token_hex(8)
    return salt + "$" + hashlib.pbkdf2_hmac("sha256", p.encode(), salt.encode(), 100_000).hex()

def me(authorization: str = Header(None)):
    try:
        uid = jwt.decode((authorization or "").replace("Bearer ", ""), SECRET, algorithms=["HS256"])["uid"]
    except Exception:
        raise HTTPException(401, "Faça login")
    u = q("select * from users where id=?", uid).fetchone()
    if not u: raise HTTPException(401, "Faça login")
    if u["plan"] != "teste" and u["plan_until"] and u["plan_until"] < datetime.now(timezone.utc).isoformat():
        q("update users set plan='teste', plan_until=null where id=?", u["id"]); db.commit()   # assinatura vencida
        u = q("select * from users where id=?", u["id"]).fetchone()
    return u

def trial_left(u):
    """Segundos restantes do teste grátis (None se a conta tem plano pago)."""
    if u["plan"] != "teste": return None
    if not u["trial_until"]: return 0
    return max(0, int((datetime.fromisoformat(u["trial_until"]) - datetime.now(timezone.utc)).total_seconds()))

def ativo(u=Depends(me)):
    if trial_left(u) == 0:
        raise HTTPException(402, "Seu teste grátis terminou. Assine um plano para continuar.")
    return u

def spend(u, kind):
    day = date.today().isoformat()
    q("insert or ignore into usage values(?,?,?,0)", u["id"], day, kind)
    if u["plan"] == "teste":   # teste: limite total (não diário)
        total = q("select coalesce(sum(n),0) n from usage where user_id=? and kind=?", u["id"], kind).fetchone()["n"]
        if total >= TESTE_LIM[kind]:
            raise HTTPException(402, "Seu teste grátis inclui 1 busca e até 3 sites. Assine um plano para continuar.")
    else:
        n = q("select n from usage where user_id=? and day=? and kind=?", u["id"], day, kind).fetchone()["n"]
        if n >= LIMITS[u["plan"]]:
            raise HTTPException(402, f"Limite diário do plano {u['plan']} atingido. Faça upgrade para continuar.")
    q("update usage set n=n+1 where user_id=? and day=? and kind=?", u["id"], day, kind); db.commit()

@app.post("/api/register")
async def register(r: Request):
    d = await r.json()
    email = d["email"].lower().strip()
    try:
        q("insert into users(email,pw,trial_until) values(?,?,?)", email, hpw(d["password"]), (datetime.now(timezone.utc) + timedelta(minutes=TESTE_MIN)).isoformat())
        pend = q("select plan from pending where email=?", email).fetchone()
        if pend: q("update users set plan=? where email=?", pend["plan"], email)   # pagou antes de criar a conta
        db.commit()
    except Exception:
        raise HTTPException(400, "E-mail já cadastrado ou dados inválidos")
    return await login(r)

@app.post("/api/login")
async def login(r: Request):
    d = await r.json()
    u = q("select * from users where email=?", d["email"].lower().strip()).fetchone()
    if not u or hpw(d["password"], u["pw"].split("$")[0]) != u["pw"]:
        raise HTTPException(401, "E-mail ou senha incorretos")
    tok = jwt.encode({"uid": u["id"], "exp": datetime.now(timezone.utc) + timedelta(days=30)}, SECRET)
    return {"token": tok, "plan": u["plan"]}

@app.post("/api/checkout")
async def checkout(r: Request, u=Depends(me)):
    """Cria a página de pagamento do Mercado Pago (Pix, cartão de crédito e débito, conforme habilitado na sua conta)."""
    plan = (await r.json()).get("plan", "").lower()
    if plan not in PRICES: raise HTTPException(400, "Plano inválido")
    if not MP_TOKEN: raise HTTPException(503, "Pagamento ainda não configurado (falta MP_ACCESS_TOKEN)")
    body = {"items": [{"title": f"K2K LEADSITE - plano {plan.capitalize()} ({DIAS} dias)", "quantity": 1, "currency_id": "BRL", "unit_price": PRICES[plan]}],
            "payer": {"email": u["email"]}, "external_reference": f"{u['id']}:{plan}",
            "notification_url": f"{BASE}/api/webhook/mp?secret={HOOK}",
            "back_urls": {"success": PANEL, "pending": PANEL, "failure": PANEL}, "auto_return": "approved",
            "excluded_payment_types": [{"id": "ticket"}]}   # sem boleto
    async with httpx.AsyncClient(timeout=20) as c:
        res = await c.post("https://api.mercadopago.com/checkout/preferences", headers={"Authorization": f"Bearer {MP_TOKEN}"}, json=body)
    if res.status_code >= 300: raise HTTPException(502, "Não foi possível criar o pagamento. Tente novamente.")
    return {"url": res.json()["init_point"]}

@app.post("/api/webhook/mp")
async def mp_hook(r: Request, secret: str = ""):
    """Notificação do Mercado Pago: confere o pagamento na API deles antes de liberar o plano."""
    if not secrets.compare_digest(secret, HOOK): raise HTTPException(403)
    try: d = await r.json()
    except Exception: d = {}
    tipo = d.get("type") or r.query_params.get("type")
    pid = (d.get("data") or {}).get("id") or r.query_params.get("data.id")
    if (tipo and tipo != "payment") or not pid: return {"ok": True}
    if not MP_TOKEN: raise HTTPException(503, "MP_ACCESS_TOKEN ausente")
    async with httpx.AsyncClient(timeout=20) as c:
        p = (await c.get(f"https://api.mercadopago.com/v1/payments/{pid}", headers={"Authorization": f"Bearer {MP_TOKEN}"})).json()
    if p.get("status") != "approved" or q("select 1 from payments where id=?", str(pid)).fetchone(): return {"ok": True}
    try:
        uid, plan = str(p.get("external_reference", "")).split(":")
        valor = float(p.get("transaction_amount", 0))
    except ValueError:
        return {"ok": True}
    u = q("select * from users where id=?", int(uid)).fetchone()
    if not u or plan not in PRICES or abs(valor - PRICES[plan]) > 0.01: return {"ok": False}   # valor diferente: não libera
    agora = datetime.now(timezone.utc)
    inicio = agora
    if u["plan"] == plan and u["plan_until"] and u["plan_until"] > agora.isoformat():
        inicio = datetime.fromisoformat(u["plan_until"])   # renovação antecipada soma ao tempo restante
    q("update users set plan=?, plan_until=? where id=?", plan, (inicio + timedelta(days=DIAS)).isoformat(), u["id"])
    q("insert into payments values(?,?,?,?,?)", str(pid), u["id"], plan, valor, agora.isoformat()); db.commit()
    return {"ok": True}

def achar_email(o):
    """Procura o e-mail do comprador em qualquer lugar do JSON enviado pelo checkout."""
    if isinstance(o, dict):
        for k, v in o.items():
            if k.lower() in ("email", "e-mail", "customer_email") and isinstance(v, str) and "@" in v: return v.lower().strip()
        o = list(o.values())
    if isinstance(o, list):
        for v in o:
            e = achar_email(v)
            if e: return e

@app.post("/api/webhook/payment")
# Para outros checkouts. URL por produto/evento: ?secret=...&plan=pro (aprovado) e ?secret=...&plan=teste (cancelamento/reembolso)
async def payment(r: Request, secret: str = "", plan: str = ""):
    if not secrets.compare_digest(secret, HOOK): raise HTTPException(403)
    d = await r.json()
    plan = plan or (d.get("plan") if isinstance(d, dict) else None) or "pro"
    email = achar_email(d)
    if plan not in PLANOS or not email: raise HTTPException(400, "plano ou e-mail não encontrados")
    if q("select 1 from users where email=?", email).fetchone():
        q("update users set plan=? where email=?", plan, email)
    else:  # comprou antes de criar a conta: o plano é aplicado no cadastro
        q("insert or replace into pending values(?,?)", email, plan)
    db.commit(); return {"ok": True, "email": email, "plan": plan}

DEMO = ["Forno de Ouro", "Do Bairro", "Premium", "Central", "Express"]

@app.post("/api/search")
async def search(r: Request, u=Depends(ativo)):
    d = await r.json(); niche, city = d["niche"], d["city"]; spend(u, "search"); out = []
    if GKEY:
        async with httpx.AsyncClient(timeout=20) as c:
            res = await c.post("https://places.googleapis.com/v1/places:searchText",
                headers={"X-Goog-Api-Key": GKEY, "X-Goog-FieldMask": "places.displayName,places.formattedAddress,places.nationalPhoneNumber,places.websiteUri"},
                json={"textQuery": f"{niche} em {city}", "languageCode": "pt-BR", "pageSize": 20})
        for p in res.json().get("places", []):
            if p.get("nationalPhoneNumber") and not p.get("websiteUri"):   # só quem tem telefone e ainda não tem site
                out.append((p["displayName"]["text"], p.get("formattedAddress", ""), p["nationalPhoneNumber"], 0))
    else:  # modo demonstração (sem chave do Google): dados fictícios
        out = [(f"{niche} {n}", f"Rua Exemplo, {10+i*7} - {city}", f"(34) 9{8000+i*37:04d}-{1000+i*91:04d}", 1) for i, n in enumerate(DEMO)]
    for n, a, p, demo in out:
        q("insert into leads(user_id,name,niche,city,addr,phone,demo) values(?,?,?,?,?,?,?)", u["id"], n, niche, city, a, p, demo)
    db.commit()
    return await leads(u)

@app.get("/api/leads")
async def leads(u=Depends(me)):
    tl = trial_left(u); fechado = tl == 0   # teste terminado: acesso fechado até o pagamento
    rows = [] if fechado else q("select l.*, s.slug, s.locked from leads l left join sites s on s.lead_id=l.id where l.user_id=? order by l.id desc limit 200", u["id"]).fetchall()
    return {"plan": u["plan"], "trial_left": tl, "trial_expired": fechado, "leads": [dict(x) for x in rows], "base": BASE, "root": ROOT, "plan_until": u["plan_until"], "prices": PRICES}

@app.patch("/api/leads/{lid}")
async def status(lid: int, r: Request, u=Depends(ativo)):
    q("update leads set status=? where id=? and user_id=?", (await r.json())["status"], lid, u["id"]); db.commit(); return {"ok": True}

@app.post("/api/leads/{lid}/site")
async def make_site(lid: int, r: Request, u=Depends(ativo)):
    l = q("select * from leads where id=? and user_id=?", lid, u["id"]).fetchone()
    if not l: raise HTTPException(404)
    tpl = int((await r.json()).get("template", 0))
    s = q("select * from sites where lead_id=?", lid).fetchone()
    if s: q("update sites set template=? where lead_id=?", tpl, lid)
    else:
        spend(u, "site")
        slug = re.sub(r"[^a-z0-9]+", "-", l["name"].lower()).strip("-")[:30] + "-" + secrets.token_hex(2)
        q("insert into sites(lead_id,user_id,slug,template) values(?,?,?,?)", lid, u["id"], slug, tpl)
    db.commit(); return await leads(u)

@app.post("/api/leads/{lid}/unlock")
async def unlock(lid: int, u=Depends(ativo)):
    q("update sites set locked=0 where lead_id=? and user_id=?", lid, u["id"]); db.commit(); return {"ok": True}

CATS = [  # ordem importa: a primeira que casar vence
 ('seguranca', 'seguranca|avcb|hidrante|extintor|sinalizacao|hidrostatic|camera|alarme|portoes|interfone'),
 ('educacao', 'escola|curso|professor|autoescola'),
 ('homecare', 'home ?care'),
 ('saude', 'clinica|dentist|fisio|medic|psicolog|veterin'),
 ('juridico', 'advogad|contabil|despachant'),
 ('eventos', 'banda|bartender|cerimonial|decorador|\\bdjs?\\b|recreacao|festa|fotograf|garcon|filmagem|brinquedo'),
 ('alimentacao', '\\bbares?\\b|buffet|churrasq|confeit|cozinh|hambur|chef|pizza|restaur'),
 ('auto', 'auto|borrach|guincho|vistoria|pelicula|lava-rapido|pneu|funilaria|martelinho|mecanic'),
 ('construcao', 'arquitet|azulej|construtor|eletricist|solar|impermeab|poco|encanad|engenheir|gesseir|\\bgas\\b|marcenar|marmorar|pedreir|pintor|serralher|telhad|vidracar'),
 ('tech', 'marketing|sites|designer|certificacao|recuperacao de dados|cabeamento|suporte de ti|video|aplicativos'),
 ('comercio', 'assistencia|e-commerce|persiana|cortina|ar-condicionado'),
]
SCRIPTS = {  # 3 abordagens por categoria; variáveis: {n} nome, {c} cidade, {url} link do site
 'saude': [
  'Olá! Vi o {n} no Google e preparei uma página de demonstração, com endereço, telefone e agendamento pelo WhatsApp: {url}\nPosso explicar como funciona?',
  'Oi, tudo bem? Muita gente em {c} pesquisa o profissional antes de marcar consulta. Fiz um site de exemplo para o {n}: {url}\nSe gostar, coloco no ar com o endereço de vocês.',
  'Bom dia! Montei, sem compromisso, um site para o {n} com agendamento direto no WhatsApp: {url}\nTem 2 minutos para dar uma olhada?'],
 'homecare': [
  'Olá! Vi o {n} no Google e preparei uma página de demonstração para as famílias entrarem em contato, com serviços e WhatsApp: {url}\nPosso explicar?',
  'Oi, tudo bem? Quem procura cuidado em casa para um familiar em {c} costuma pesquisar bastante antes de decidir. Fiz um site de exemplo para o {n}: {url}\nSe gostar, coloco no ar com a identidade de vocês.',
  'Bom dia! Montei, sem compromisso, um site para o {n} receber pedidos de orçamento e de atendimento pelo WhatsApp: {url}\nTem 2 minutos para ver?'],
 'juridico': [
  'Olá! Vi o {n} no Google e notei que ainda não há um site. Fiz uma demonstração com áreas de atuação e contato direto: {url}\nPosso explicar?',
  'Bom dia! Quem procura esse serviço em {c} costuma pesquisar antes de ligar. Montei um site de exemplo para o {n}: {url}\nSe fizer sentido, ajusto com a identidade de vocês.',
  'Oi! Preparei um site simples e sério para o {n}, sem compromisso: {url}\nTem um minuto para ver?'],
 'alimentacao': [
  'Oi! Vi o {n} no Google e montei uma página de demonstração com endereço, telefone e botão de pedido no WhatsApp: {url}\nQuer dar uma olhada?',
  'Olá! Quem procura onde comer em {c} costuma olhar o Google antes. Fiz um site de exemplo para o {n}: {url}\nSe gostar, coloco no ar com o seu endereço.',
  'Boa tarde! Criei um site para o {n}, sem compromisso, para os clientes chamarem direto no WhatsApp: {url}\nPosso te explicar rapidinho?'],
 'auto': [
  'Olá! Vi o {n} no Google e preparei um site de demonstração com endereço, telefone e orçamento pelo WhatsApp: {url}\nPosso explicar como funciona?',
  'Oi, tudo bem? Quem precisa desse serviço em {c} normalmente pesquisa no celular. Fiz um site de exemplo para o {n}: {url}\nSe gostar, coloco no ar.',
  'Bom dia! Montei sem compromisso um site para o {n} receber pedidos de orçamento pelo WhatsApp: {url}\nTem 2 minutos para ver?'],
 'construcao': [
  'Olá! Vi o {n} no Google e fiz um site de demonstração com seus serviços e contato direto no WhatsApp: {url}\nPosso explicar?',
  'Oi! Quem contrata esse serviço em {c} geralmente pede indicação ou pesquisa online. Preparei um site de exemplo para o {n}: {url}\nSe gostar, ajusto com seus trabalhos.',
  'Bom dia! Montei, sem compromisso, um site para o {n} receber orçamentos pelo WhatsApp: {url}\nQuer dar uma olhada?'],
 'servicos': [
  'Olá! Vi o {n} no Google e notei que ainda não tem um site. Montei uma demonstração, sem compromisso: {url}\nPosso explicar como funciona?',
  'Oi, tudo bem? Fiz um site de exemplo para o {n}. Dá uma olhada: {url}\nSe gostar, deixo no ar com o endereço de vocês.',
  'Bom dia! Preparei um site para o {n} aparecer melhor em {c}: {url}\nTem 2 minutos para ver?'],
 'comercio': [
  'Olá! Vi o {n} no Google e preparei um site de demonstração com serviços, endereço e pedido de orçamento pelo WhatsApp: {url}\nPosso explicar?',
  'Oi! Quem precisa de conserto ou compra em {c} pesquisa no celular antes de sair de casa. Fiz um site de exemplo para o {n}: {url}\nSe gostar, coloco no ar.',
  'Boa tarde! Montei sem compromisso um site para o {n} receber contatos pelo WhatsApp: {url}\nQuer ver?'],
 'eventos': [
  'Olá! Vi o {n} no Google e fiz um site de demonstração com portfólio e contato direto para orçamentos: {url}\nPosso explicar?',
  'Oi! Quem organiza uma festa em {c} costuma comparar fornecedores online. Preparei um site de exemplo para o {n}: {url}\nSe gostar, ajusto com suas fotos.',
  'Bom dia! Montei sem compromisso um site para o {n} receber pedidos de orçamento pelo WhatsApp: {url}\nTem 2 minutos?'],
 'educacao': [
  'Olá! Vi o {n} no Google e preparei um site de demonstração com cursos, horários e matrícula pelo WhatsApp: {url}\nPosso explicar?',
  'Oi! Pais e alunos de {c} pesquisam antes de escolher onde estudar. Fiz um site de exemplo para o {n}: {url}\nSe gostar, coloco no ar.',
  'Bom dia! Montei sem compromisso um site para o {n} receber interessados pelo WhatsApp: {url}\nQuer dar uma olhada?'],
 'tech': [
  'Olá! Vi o {n} no Google e montei uma demonstração de site com serviços e contato comercial: {url}\nPosso explicar como funciona o modelo?',
  'Oi! Sei que vocês já entendem do assunto, então fui direto: preparei um site de exemplo para o {n}: {url}\nAlguma chance de conversarmos sobre parceria?',
  'Bom dia! Criei sem compromisso uma página para o {n}: {url}\nTem 2 minutos para ver?'],
 'seguranca': [
  'Olá! Vi o {n} no Google e preparei um site de demonstração com serviços, certificações e pedido de orçamento: {url}\nPosso explicar?',
  'Oi! Empresas de {c} que precisam desse serviço costumam pesquisar antes de contratar. Fiz um site de exemplo para o {n}: {url}\nSe gostar, coloco no ar.',
  'Bom dia! Montei sem compromisso um site para o {n} receber orçamentos pelo WhatsApp: {url}\nQuer ver?'],
}

def categoria(niche):
    t = "".join(c for c in unicodedata.normalize("NFD", niche.lower()) if unicodedata.category(c) != "Mn")
    return next((k for k, p in CATS if re.search(p, t)), "servicos")

@app.get("/api/leads/{lid}/script")
async def script(lid: int, n: int = 0, u=Depends(ativo)):
    l = q("select l.*, s.slug from leads l left join sites s on s.lead_id=l.id where l.id=? and l.user_id=?", lid, u["id"]).fetchone()
    if not l: raise HTTPException(404)
    url = (f"https://{l['slug']}.{ROOT}" if ROOT else f"{BASE}/s/{l['slug']}") if l["slug"] else "(gere o site primeiro)"
    cat = categoria(l["niche"])
    txt = SCRIPTS[cat][n % 3].format(n=l["name"], c=l["city"], url=url)
    ph = re.sub(r"\D", "", l["phone"]); ph = ph if ph.startswith("55") else "55" + ph
    return {"text": txt, "wa": f"https://wa.me/{ph}?text=" + __import__("urllib.parse").parse.quote(txt), "categoria": cat}

TPL = [("#2a4bff", "#fff", "8px"), ("#1d3b2f", "#f5e9c8", "2px"), ("#ff5a36", "#fff", "99px")]
def render(l, s, download=False):
    c1, c2, rad = TPL[s["template"] % 3]; ph = re.sub(r"\D", "", l["phone"]); ph = ph if ph.startswith("55") else "55" + ph
    lock = "" if (download or not s["locked"]) else '<div style="position:fixed;inset:auto 0 0 0;background:#14173a;color:#fff;padding:12px;text-align:center;font:600 15px sans-serif;z-index:9">Site em demonstração — peça a liberação ao responsável</div>'
    return f"""<!DOCTYPE html><html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{E(l['name'])} — {E(l['city'])}</title>
<style>body{{margin:0;font:17px/1.6 system-ui,sans-serif;color:#222}}header{{background:{c1};color:{c2};padding:64px 20px;text-align:center}}h1{{margin:0;font-size:clamp(30px,6vw,52px)}}
main{{max-width:640px;margin:0 auto;padding:32px 20px 90px}}a.b{{display:inline-block;background:{c1};color:{c2};padding:14px 26px;border-radius:{rad};text-decoration:none;font-weight:700;margin-top:12px}}</style></head>
<body><header><h1>{E(l['name'])}</h1><p>{E(l['niche'])} em {E(l['city'])}</p></header>
<main><h2>Fale com a gente</h2><p>{E(l['addr'])}<br>Telefone: {E(l['phone'])}</p><a class="b" href="https://wa.me/{ph}">Chamar no WhatsApp</a></main>{lock}</body></html>"""

@app.middleware("http")
async def subdominio(request: Request, call_next):
    """slug.ROOT_DOMAIN entrega o site do cliente; o domínio raiz, www e painel entregam o painel."""
    host = request.headers.get("host", "").split(":")[0].lower()
    if ROOT and host.endswith("." + ROOT):
        label = host[: -len(ROOT) - 1]
        if label not in RESERVED and "." not in label and not request.url.path.startswith("/api"):
            s = q("select * from sites where slug=?", label).fetchone()
            if not s: return HTMLResponse("<h1>Site não encontrado</h1>", status_code=404)
            return HTMLResponse(render(q("select * from leads where id=?", s["lead_id"]).fetchone(), s))
    return await call_next(request)

@app.get("/s/{slug}", response_class=HTMLResponse)
async def public_site(slug: str):
    s = q("select * from sites where slug=?", slug).fetchone()
    if not s: raise HTTPException(404)
    return render(q("select * from leads where id=?", s["lead_id"]).fetchone(), s)

@app.get("/api/leads/{lid}/download")
async def download(lid: int, u=Depends(ativo)):
    s = q("select * from sites where lead_id=? and user_id=?", lid, u["id"]).fetchone()
    if not s or s["locked"]: raise HTTPException(403, "Libere o site antes de baixar")
    return Response(render(q("select * from leads where id=?", lid).fetchone(), s, True), media_type="text/html",
                    headers={"Content-Disposition": f"attachment; filename={s['slug']}.html"})

def pagina(nome): return open(os.path.join(PASTA, nome), encoding="utf-8").read()

@app.get("/", response_class=HTMLResponse)
async def home(request: Request):
    host = request.headers.get("host", "").split(":")[0].lower()
    if not ROOT or host.startswith("painel."): return pagina("app.html")   # painel
    return pagina("landing.html")                                          # raiz e www: página de vendas

@app.get("/vendas", response_class=HTMLResponse)
async def vendas(): return pagina("landing.html")
