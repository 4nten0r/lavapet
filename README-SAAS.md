# Lava Pet SaaS

## Objetivo
Agenda online de **um petshop**: portal do cliente, painel do gestor e API no mesmo backend (`server.py`).

- `/` abre o portal do cliente e `/admin`, o painel.
- O portal só abre para clientes depois que a configuração for salva pela primeira vez.

### Vários petshops (opcional)
`MULTI_LOJA=1` libera a criação de lojas em **Config**, cada uma com endereço próprio (`/patinhas`), configuração e
agenda. Com duas ou mais, `/` leva à landing, então divulgue sempre o link completo. Mudar o endereço invalida links
e QR codes antigos.

## Como executar

1. Crie o `.env` a partir do exemplo:
```bash
cp .env.example .env
# edite ADMIN_EMAIL, ADMIN_PASSWORD, DEFAULT_PETSHOP_NAME e JWT_SECRET
```
O servidor não inicia com `JWT_SECRET` ausente, com menos de 32 caracteres ou igual ao exemplo, nem cria o primeiro
acesso com senha curta ou padrão.

2. Instale as dependências uma vez:
```bash
python -m pip install -r requirements.txt
```

3. Inicie o backend (ele serve o front + a API na mesma porta):
```bash
python server.py
```

4. Acesse:
- Portal do cliente: `http://127.0.0.1:5000/`
- Painel do gestor: `http://127.0.0.1:5000/admin`
- Sobre: `http://127.0.0.1:5000/sobre`

5. Primeiro acesso: entre no `/admin` com `ADMIN_EMAIL` + `ADMIN_PASSWORD`
do `.env`. Depois abra **Config** e preencha nome, WhatsApp, horários,
serviços e Pix. O portal passa a refletir essa configuração
automaticamente (`GET /api/public/config`).

Não precisa de `python -m http.server` separado nem de planilha. Deixe
`api-config.js` com `LAVAPET_SAAS_URL = ''` (mesma origem) e
`LAVAPET_API_URL = ''` (planilha desativada).

## Endpoints públicos (portal, sem login)

Todos recebem `?loja=<endereço>`. Sem ele, só respondem se houver uma única loja.

- `GET /api/public/config` — configuração oficial da loja.
- `GET /api/public/slots?data=AAAA-MM-DD&servico=Banho` — horários livres e indisponíveis, considerando a duração do serviço.
- `POST /api/public/appointments` — cria reserva com trava anti-conflito
(409 `Horário já reservado` se não houver vaga). Preço, duração e código são definidos pelo servidor.

## Endpoints principais

### POST /api/auth/login
Body:

```json
{
  "email": "gestor@sualoja.com",
  "password": "sua-senha"
}
```

Resposta:

```json
{
  "token": "jwt",
  "user": {
    "id": "...",
    "name": "Admin Master",
    "email": "admin@lavapet.com",
    "role": "super_admin",
    "petshop_id": "...",
    "selected_petshop_id": "..."
  },
  "petshops": []
}
```

### POST /api/auth/select-petshop
Header:

```http
Authorization: Bearer <token>
```

Body:

```json
{
  "petshop_id": "..."
}
```

### GET /api/petshops
Lista petshops acessíveis ao usuário autenticado.

### POST /api/petshops
Cria um novo petshop (apenas `super_admin`): `{"name": "Patinhas", "slug": "patinhas"}`. Sem `slug`, ele sai do nome.

### PUT /api/petshops/<id>
Muda o endereço: `{"slug": "novo-endereco"}` (apenas `super_admin`).

### GET /api/users
Lista usuários por petshop.

### POST /api/users
Cria novo usuário (super admin ou admin do petshop).

Body:

```json
{
  "name": "Maria Silva",
  "email": "maria@exemplo.com",
  "password": "senha-segura",
  "role": "funcionario",
  "petshop_id": "..."
}
```

Se `petshop_id` não for enviado, o backend usa o petshop selecionado pelo usuário autenticado.

### POST /api/auth/change-password
Troca a senha do usuário autenticado sem armazenar credenciais no navegador.

```json
{
  "current_password": "senha-atual",
  "new_password": "nova-senha"
}
```

### GET/POST /api/config
Lê ou grava as configurações do petshop selecionado. Só administradores gravam.

### POST /api/bloqueios
Bloqueia ou libera uma data: `{"data": "2027-01-01", "bloqueado": true}`. Só administradores.

### GET /api/slots
Horários livres para o balcão (`data` e `servico` na query).

### GET/POST /api/appointments
Lista ou cria agendamentos persistidos no petshop selecionado.

### PUT/DELETE /api/appointments/<id>
Atualiza status ou remove um agendamento existente.

## Regras de negócio
- `super_admin` pode ver todos os petshops e todos os usuários.
- `admin_petshop` só gerencia um petshop.
- `funcionario` opera a agenda, mas não altera configuração, folgas nem vê usuários.
- Portal e balcão usam a mesma regra de vaga: duração do serviço e atendimentos simultâneos (**Config**).
- O balcão pode agendar em dia fechado ou fora da grade (encaixe), mas nunca acima da capacidade.
- O portal aceita até 10 reservas por hora por conexão e 5 em aberto por WhatsApp (429 acima disso). Ajuste em `RESERVAS_POR_IP_HORA` e `RESERVAS_ABERTAS_POR_TELEFONE`. O balcão não tem esse limite.
- Após 8 tentativas de login com falha em 15 minutos, o acesso daquele e-mail e IP é pausado.
- A seleção de petshop fica centralizada no backend, não no navegador.

## Uso no painel
- A autenticação usa JWT em memória durante a sessão.
- O seletor do cabeçalho troca o petshop no backend para usuários com acesso a mais de um tenant.
- Em **Config**, o gestor pode cadastrar usuários, alterar a própria senha e editar a configuração da empresa.
- Agendamentos manuais e alterações de status são enviados para o backend.
- `localStorage` ainda pode conter dados de compatibilidade da interface antiga, mas não é usado para validar autenticação, senha ou autorização de tenant.

## Produção gratuita: Render + Neon
O Render roda o `server.py` e o Neon guarda os dados, porque o disco do plano grátis é apagado a cada pausa.

1. **Banco:** crie um projeto em neon.com, região **AWS US East (N. Virginia)**, e copie a *connection string* com
   pooling (o host contém `-pooler`).
2. **Servidor:** no Render, New > Blueprint, escolha este repositório. O `render.yaml` já traz a configuração.
3. Preencha `DATABASE_URL`, `ADMIN_EMAIL`, `ADMIN_PASSWORD` (8+ caracteres) e `DEFAULT_PETSHOP_NAME`. O `JWT_SECRET`
   é gerado sozinho.
4. Abra `https://<nome>.onrender.com/admin`, entre, abra **Config**, revise e salve.
5. Faça uma reserva de teste em `/` e confira na agenda.

Limites do plano grátis:
- Após 15 minutos sem acesso o servidor pausa, e o próximo visitante espera cerca de 1 minuto. Com o painel aberto,
  ele não pausa.
- O próprio Render não recomenda o plano grátis para produção.
- O Neon grátis só recupera dados das últimas 6 horas. Baixe o backup em **Config > Exportar Backup** toda semana.
  O arquivo tem nome e telefone de clientes: guarde em local restrito. Não há botão para restaurar; a volta é manual.
- O Neon grátis dá 100 horas de computação (CU-h) por mês. O painel consulta a agenda a cada 30 segundos e mantém o
  banco ativo: feche-o fora do expediente. Se a cota acabar, a agenda para até o mês seguinte.

## Produção na Vercel (exige plano pago para uso comercial)
O `server.py` roda como função Python em São Paulo (`gru1`) e entrega páginas e API no mesmo domínio.
Os dados ficam em Postgres, porque o disco da Vercel é temporário. Sem `DATABASE_URL`, o servidor não sobe lá.

1. **Plano:** o Hobby é só para uso pessoal ou não comercial. Para operar com lojas, use o Pro.
2. **Banco:** na Vercel, Storage/Marketplace > Neon, região **São Paulo** (não dá para trocar depois).
   Conecte ao projeto e marque *Preview* em "Create database branch for deployment", para que os testes não usem
   os dados reais. A integração cria `DATABASE_URL` sozinha.
3. **Variáveis** (Settings > Environment Variables): `JWT_SECRET`, `ADMIN_EMAIL`, `ADMIN_PASSWORD` e
   `DEFAULT_PETSHOP_NAME`. Use um `JWT_SECRET` diferente em Preview. `TRUST_PROXY` não é necessária.
4. **Prévia:** faça um novo deploy do branch e teste o login, uma reserva e a agenda.
5. **Produção:** junte o branch na `main`. As tabelas e o primeiro acesso são criados na primeira visita.
6. Entre em `/admin`, abra **Config**, revise e salve. Só então o link da loja abre para clientes.

Reservas de um `saas.db` antigo não vão sozinhas para o Postgres. Confira também a janela de recuperação do plano
do Neon: ela é o seu backup.

## Produção em servidor próprio
- `python server.py` já sobe com Waitress; coloque HTTPS na frente e defina `TRUST_PROXY=1`. Não defina sem proxy, pois o visitante poderia falsificar o IP.
- Sem `DATABASE_URL`, os dados ficam em `saas.db`: faça backup desse arquivo.
- Front em outro domínio: informe-o em `CORS_ORIGINS` e aponte `LAVAPET_SAAS_URL` para o backend.
- `APP_DEBUG=1` liga o depurador só nesta máquina.

## Testes
```bash
python -m unittest discover -s tests
# Em Postgres (o banco é apagado; o nome precisa terminar em _teste):
TEST_DATABASE_URL=postgresql://usuario@localhost/lavapet_teste python -m unittest discover -s tests
```
