# K2K LEADSITE

## Rodar no seu computador (Windows, Mac ou Linux)
Precisa do Python 3.10 ou mais novo (python.org). Depois:
- **Windows:** dê dois cliques em `iniciar.bat`
- **Mac / Linux:** no terminal, `./iniciar.sh` (se der "permissão negada": `chmod +x iniciar.sh`)
O script cria o ambiente, instala tudo, cria o `.env` a partir do `.env.example` e abre http://localhost:8000. Sem o Google, a busca usa leads de exemplo.

## Rodar com Docker (qualquer sistema com Docker)
`docker compose up --build` e abra http://localhost:8000. O banco fica na pasta `dados`.
Antes, copie `.env.example` para `.env` e preencha.

## Variáveis de ambiente
- JWT_SECRET, WEBHOOK_SECRET: troque por valores longos e aleatórios
- GOOGLE_API_KEY: chave da Places API (New). Sem ela, a busca usa leads de exemplo. Com ela, só aparecem comércios com telefone e sem site.
- ROOT_DOMAIN=k2kleadsite.com.br e BASE_URL=https://k2kleadsite.com.br
- DB_PATH=/data/data.db (disco persistente; sem ele o SQLite é apagado a cada deploy)
- MP_ACCESS_TOKEN: Access Token de produção do Mercado Pago

## Render
- Build: `pip install -r requirements.txt` | Start: `uvicorn main:app --host 0.0.0.0 --port $PORT`
- Disco persistente montado em /data.
- Domínios no serviço: k2kleadsite.com.br e *.k2kleadsite.com.br (a raiz também precisa apontar para o Render).
- DNS: registros pedidos pelo Render para a raiz e para o curinga `*` (inclui `_acme-challenge`).

## Endereços
- k2kleadsite.com.br e www: página de vendas (landing.html)
- painel.k2kleadsite.com.br: painel de acesso (o curinga * no DNS já cobre este nome)
- nome-do-negocio-xxxx.k2kleadsite.com.br: site de cada cliente
- Em desenvolvimento local (sem ROOT_DOMAIN): / abre o painel e /vendas abre a página de vendas

## Subdomínios por cliente
Cada site fica em https://nome-do-negocio-xxxx.k2kleadsite.com.br. O painel abre na raiz, em www ou em painel (nomes reservados).

## Planos e pagamento (Mercado Pago: Pix, crédito, débito)
- Plano `teste` (grátis): 1 busca e até 3 sites, durante 10 minutos após o cadastro (`TESTE_MIN` e `TESTE_LIM` no main.py). Depois o acesso fecha até o pagamento. Starter R$ 97,00 e Pro R$ 599,99 por 30 dias. Preços em `PRICES` no main.py; devem ser iguais aos da página de vendas.
- O botão "Assinar" abre a página de pagamento. O Mercado Pago avisa /api/webhook/mp, o sistema confere pagamento e valor na API deles e libera 30 dias. Ao vencer, o acesso fecha até o novo pagamento; ao ser confirmado, o painel reabre sozinho.
- Os métodos disponíveis dependem do que está habilitado na sua conta do Mercado Pago. Boleto desativado.
- Outros checkouts: POST /api/webhook/payment?secret=WEBHOOK_SECRET&plan=pro (aprovado) ou &plan=teste (cancelado/reembolso). O e-mail do comprador é procurado no JSON. Se a pessoa pagar antes de criar a conta, o plano é aplicado no cadastro.
