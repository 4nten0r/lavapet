import hashlib
import hmac
import ipaddress
import json
import math
import os
import re
import sqlite3
import sys
import threading
import time
import unicodedata
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import bcrypt
import jwt
from dotenv import load_dotenv
from flask import Flask, g, has_request_context, jsonify, redirect, request, send_from_directory

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.getenv("DB_PATH") or BASE_DIR / "saas.db")
# Com DATABASE_URL usa Postgres (produção); sem ela, o arquivo SQLite (uso local).
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
NA_VERCEL = bool(os.getenv("VERCEL"))
NO_RENDER = bool(os.getenv("RENDER"))
# Desligado, o sistema atende um petshop só e não deixa criar outros.
MULTI_LOJA = os.getenv("MULTI_LOJA") == "1"
JWT_SECRET = os.getenv("JWT_SECRET", "")
JWT_ALGORITHM = "HS256"
APP_PORT = int(os.getenv("APP_PORT") or os.getenv("PORT") or "5000")
APP_TIMEZONE = ZoneInfo(os.getenv("APP_TIMEZONE", "America/Sao_Paulo"))
DEFAULT_ADMIN_EMAIL = os.getenv("ADMIN_EMAIL", "").strip().lower()
DEFAULT_ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
DEFAULT_PETSHOP_NAME = os.getenv("DEFAULT_PETSHOP_NAME", "Lavapet Demo")
# Origens extras autorizadas a chamar a API, separadas por vírgula. Vazio = só a mesma origem.
CORS_ORIGINS = [o.strip().rstrip("/") for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()]

SENHAS_INSEGURAS = {"123456", "troque-por-uma-senha-forte"}
STATUS_VALIDOS = {"Confirmado", "Em Atendimento", "Concluído", "Cancelado"}
DURACAO_PADRAO = 60
DIAS_MAX_ANTECEDENCIA = 365
LOGIN_MAX_FALHAS = 8
LOGIN_JANELA_SEGUNDOS = 15 * 60
# Freio a reservas falsas no portal. O balcão não tem limite.
RESERVAS_POR_IP_HORA = int(os.getenv("RESERVAS_POR_IP_HORA", "10"))
RESERVAS_ABERTAS_POR_TELEFONE = int(os.getenv("RESERVAS_ABERTAS_POR_TELEFONE", "5"))

# Únicos arquivos que o servidor entrega. Nunca servir a pasta inteira:
# nela ficam o banco, o .env e o código do backend.
ARQUIVOS_PUBLICOS = {
    "preview.html", "admin.html", "landing.html", "privacidade.html",
    "script.js", "admin.js", "config.js", "api-config.js", "orbit.css",
}
PAGINAS = {
    "agendar": "preview.html",
    "admin": "admin.html",
    "gestor": "admin.html",
    "sobre": "landing.html",
    "privacidade": "privacidade.html",
}

# Endereços que uma loja não pode usar (páginas atuais e nomes úteis no futuro).
SLUGS_RESERVADOS = set(PAGINAS) | {
    "api", "app", "assets", "static", "www", "login", "conta", "cadastro", "planos", "precos",
    "suporte", "ajuda", "blog", "termos", "loja", "lojas", "preview", "landing", "script", "config",
}

if len(JWT_SECRET) < 32 or JWT_SECRET.startswith("troque-por"):
    sys.exit(
        "JWT_SECRET ausente ou inseguro. Gere um com:\n"
        '  python -c "import secrets; print(secrets.token_urlsafe(48))"\n'
        "e grave no arquivo .env."
    )

if (NA_VERCEL or NO_RENDER) and not DATABASE_URL:
    sys.exit("DATABASE_URL ausente. Nesta hospedagem o disco é temporário: sem Postgres as reservas seriam perdidas.")

app = Flask(__name__, static_folder=None)


def ip_pela_cloudflare(wsgi_app):
    """O Render fica atrás da Cloudflare, que preenche este cabeçalho e descarta o enviado pelo visitante.

    X-Forwarded-For não serve lá: o Render só acrescenta valores, então o começo da lista pode ser forjado.
    """
    def aplicar(environ, start_response):
        try:
            environ["REMOTE_ADDR"] = str(ipaddress.ip_address(environ.get("HTTP_CF_CONNECTING_IP", "").strip()))
        except ValueError:
            pass
        return wsgi_app(environ, start_response)

    return aplicar


if NO_RENDER:
    app.wsgi_app = ip_pela_cloudflare(app.wsgi_app)
elif NA_VERCEL or os.getenv("TRUST_PROXY") == "1":
    # Atrás de um proxy reverso: usa o IP real do visitante nos limites.
    # A Vercel sobrescreve X-Forwarded-For, então o visitante não consegue forjá-lo.
    from werkzeug.middleware.proxy_fix import ProxyFix

    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)

if CORS_ORIGINS:
    from flask_cors import CORS

    CORS(app, resources={r"/api/*": {"origins": CORS_ORIGINS}})


class ConexaoPostgres:
    """Dá ao Postgres a mesma interface usada com o sqlite3 neste arquivo."""

    def __init__(self):
        # prepare_threshold=None: o pooler (PgBouncer) troca de conexão a cada transação.
        self._conn = psycopg.connect(
            DATABASE_URL, row_factory=dict_row, prepare_threshold=None, connect_timeout=10
        )

    def execute(self, sql, params=()):
        return self._conn.execute(sql.replace("?", "%s"), params)

    def commit(self):
        self._conn.commit()

    def close(self):
        # Durante uma requisição a conexão é reaproveitada; encerrar() a fecha no fim.
        if has_request_context() and g.get("conexao_pg") is self:
            self._conn.rollback()
        else:
            self._conn.close()

    def encerrar(self):
        self._conn.close()


if DATABASE_URL:
    import psycopg
    from psycopg.rows import dict_row

    ERROS_INTEGRIDADE = (psycopg.IntegrityError,)
else:
    ERROS_INTEGRIDADE = (sqlite3.IntegrityError,)


def get_db():
    if DATABASE_URL:
        if not has_request_context():
            return ConexaoPostgres()
        if "conexao_pg" not in g:
            g.conexao_pg = ConexaoPostgres()
        return g.conexao_pg
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


@app.teardown_appcontext
def _encerrar_conexao(_exc):
    conn = g.pop("conexao_pg", None)
    if conn:
        conn.encerrar()


def travar(conn, assunto):
    """Faz as gravações do mesmo assunto (uma loja) andarem em fila até o commit ou close."""
    if DATABASE_URL:
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(?, 0))", (assunto,))
    else:
        conn.execute("BEGIN IMMEDIATE")


class ConfiguracaoInvalida(RuntimeError):
    pass


def corpo_json():
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def texto(valor, limite=120):
    if valor is None or isinstance(valor, (dict, list, bool)):
        return ""
    # O Postgres recusa NUL e surrogates soltos, que um JSON malicioso pode trazer.
    limpo = str(valor).replace("\x00", "").encode("utf-8", "ignore").decode()
    return limpo.strip()[:limite]


def senha_confere(senha, password_hash):
    try:
        return bcrypt.checkpw(str(senha).encode("utf-8"), password_hash.encode("utf-8"))
    except ValueError:  # bcrypt recusa senhas acima de 72 bytes
        return False


def validar_senha_nova(senha):
    if not isinstance(senha, str) or len(senha) < 8:
        return "A senha precisa ter pelo menos 8 caracteres."
    if len(senha.encode("utf-8")) > 72:
        return "A senha pode ter no máximo 72 bytes."
    return None


def gerar_slug(valor):
    """'Patinhas & Cia' -> 'patinhas-cia'. É o endereço público da loja."""
    ascii_ = unicodedata.normalize("NFKD", texto(valor)).encode("ascii", "ignore").decode().lower()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_).strip("-")[:40].strip("-")
    if len(slug) < 3:
        raise ValueError("O endereço precisa ter pelo menos 3 letras ou números.")
    if slug in SLUGS_RESERVADOS:
        raise ValueError(f"O endereço '{slug}' é reservado. Escolha outro.")
    return slug


def varias_lojas(conn):
    return MULTI_LOJA or len(conn.execute("SELECT id FROM petshops LIMIT 2").fetchall()) > 1


def pode_administrar(user):
    return user["role"] in ("super_admin", "admin_petshop")


# =====================================================
# CONFIGURAÇÃO DA LOJA
# =====================================================

CONFIG_PADRAO = {
    "configurado": False,
    "nome": "Lava Pet",
    "slogan": "Estética e Conforto Animal",
    "whatsapp": "",
    "corPrimaria": "#84364c",
    "horarios": ["08:00", "09:00", "10:00", "11:00", "13:00", "14:00", "15:00", "16:00", "17:00"],
    "diasFechados": [0],
    "capacidade": 1,
    "pix": {"chave": "", "nome": "", "sinal": 30},
    "servicos": [
        {"nome": "Banho", "descricao": "Banho hidratante com shampoo neutro", "preco": 50, "duracao": 60},
        {"nome": "Tosa", "descricao": "Tosa higiênica ou geral", "preco": 60, "duracao": 60},
        {"nome": "Banho e Tosa", "descricao": "Combo completo com perfume", "preco": 90, "duracao": 90},
    ],
    "templates": {
        "confirmacao": "Olá {tutor}! Agendamento confirmado: {pet} - {servico} em {data} às {hora}. Código {codigo}. {empresa}",
        "lembrete": "Olá {tutor}! Lembrete: {pet} tem {servico} amanhã às {hora}. {empresa}",
    },
    "bloqueios": {"datas": []},
}


def normalizar_hora(valor):
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", texto(valor))
    if not m or int(m[1]) > 23 or int(m[2]) > 59:
        raise ValueError("Horário inválido. Use HH:MM.")
    return f"{int(m[1]):02d}:{m[2]}"


def normalizar_data(valor):
    valor = texto(valor)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", valor):
        raise ValueError("Data inválida. Use AAAA-MM-DD.")
    try:
        date.fromisoformat(valor)
    except ValueError:
        raise ValueError("Data inválida. Use AAAA-MM-DD.") from None
    return valor


def numero(valor, minimo, maximo, erro):
    try:
        n = float(valor)
    except (TypeError, ValueError):
        raise ValueError(erro) from None
    if isinstance(valor, bool) or not math.isfinite(n) or not minimo <= n <= maximo:
        raise ValueError(erro)
    return int(n) if n.is_integer() else n


def _lista(valor, erro):
    if not isinstance(valor, list) or not valor:
        raise ValueError(erro)
    return valor


def _objeto(valor, erro):
    if not isinstance(valor, dict):
        raise ValueError(erro)
    return valor


def _cor(valor):
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", texto(valor)):
        raise ValueError("Cor inválida.")
    return texto(valor)


def _servicos(valor):
    servicos, nomes = [], set()
    for item in _lista(valor, "Cadastre pelo menos um serviço."):
        item = _objeto(item, "Serviço inválido.")
        nome = texto(item.get("nome"))
        if not nome:
            raise ValueError("Todo serviço precisa de nome.")
        if nome in nomes:
            raise ValueError(f"Serviço repetido: {nome}.")
        nomes.add(nome)
        servicos.append({
            "nome": nome,
            "descricao": texto(item.get("descricao"), 300),
            "preco": numero(item.get("preco"), 0, 100000, f"Preço inválido em {nome}."),
            "duracao": int(numero(item.get("duracao") or DURACAO_PADRAO, 5, 720,
                                  f"Duração inválida em {nome} (5 a 720 min).")),
        })
    return servicos


def _pix(valor):
    valor = _objeto(valor, "Pix inválido.")
    return {
        "chave": texto(valor.get("chave"), 140),
        "nome": texto(valor.get("nome")),
        "sinal": numero(valor.get("sinal", 30), 0, 100, "Sinal do Pix deve ficar entre 0 e 100%."),
    }


def _templates(valor):
    valor = _objeto(valor, "Modelos de mensagem inválidos.")
    return {k: texto(valor.get(k), 1000) or padrao for k, padrao in CONFIG_PADRAO["templates"].items()}


def _bloqueios(valor):
    datas = _objeto(valor, "Bloqueios inválidos.").get("datas", [])
    if not isinstance(datas, list):
        raise ValueError("Bloqueios inválidos.")
    return {"datas": sorted({normalizar_data(d) for d in datas})}


CAMPOS_CONFIG = {
    "configurado": bool,
    "nome": lambda v: texto(v) or CONFIG_PADRAO["nome"],
    "slogan": lambda v: texto(v, 200),
    "whatsapp": lambda v: texto(v, 30),
    "corPrimaria": _cor,
    "horarios": lambda v: sorted({normalizar_hora(h) for h in _lista(v, "Informe pelo menos um horário.")}),
    "diasFechados": lambda v: sorted({int(numero(d, 0, 6, "Dia da semana inválido.")) for d in v}),
    "capacidade": lambda v: int(numero(v, 1, 50, "Atendimentos simultâneos deve ficar entre 1 e 50.")),
    "pix": _pix,
    "servicos": _servicos,
    "templates": _templates,
    "bloqueios": _bloqueios,
}


def normalizar_config(bruta, nome_loja=None, estrito=False):
    """Completa e valida a configuração.

    estrito=True (gravação) recusa valor inválido; na leitura, o campo
    inválido vindo de versões antigas cai no padrão.
    """
    cfg = json.loads(json.dumps(CONFIG_PADRAO))
    if nome_loja:
        cfg["nome"] = nome_loja
    for campo, validar in CAMPOS_CONFIG.items():
        if campo not in bruta:
            continue
        try:
            cfg[campo] = validar(bruta[campo])
        except (TypeError, ValueError) as exc:
            if estrito:
                raise ValueError(str(exc)) from None
    return cfg


def carregar_config(conn, petshop_id):
    row = conn.execute(
        "SELECT p.name, s.config_json FROM petshops p LEFT JOIN petshop_settings s ON s.petshop_id = p.id WHERE p.id = ?",
        (petshop_id,),
    ).fetchone()
    try:
        bruta = json.loads(row["config_json"]) if row and row["config_json"] else {}
    except ValueError:
        bruta = {}
    return normalizar_config(bruta if isinstance(bruta, dict) else {}, row["name"] if row else None)


def gravar_config(conn, petshop_id, cfg):
    conn.execute(
        """INSERT INTO petshop_settings (id, petshop_id, config_json, updated_at) VALUES (?, ?, ?, ?)
        ON CONFLICT(petshop_id) DO UPDATE SET config_json = excluded.config_json, updated_at = excluded.updated_at""",
        (str(uuid.uuid4()), petshop_id, json.dumps(cfg, ensure_ascii=False), datetime.now(timezone.utc).isoformat()),
    )


# =====================================================
# REGRAS DA AGENDA (portal e painel usam as mesmas)
# =====================================================

class Conflito(Exception):
    pass


class LimiteExcedido(Exception):
    pass


def telefone_normalizado(valor):
    digitos = re.sub(r"\D", "", valor or "")
    return digitos[2:] if len(digitos) > 11 and digitos.startswith("55") else digitos


def chave_visitante(petshop_id):
    """Identifica a conexão sem guardar o IP: só um hash com a chave do servidor."""
    ip = ipaddress.ip_address(request.remote_addr)
    if ip.version == 6:
        # Cada cliente IPv6 recebe um bloco /64 inteiro e poderia trocar de endereço à vontade.
        ip = ip.ipv4_mapped or ipaddress.ip_network((ip, 64), strict=False).network_address
    return hmac.new(JWT_SECRET.encode(), f"reserva|{petshop_id}|{ip}".encode(), hashlib.sha256).hexdigest()


def conferir_limites_portal(conn, petshop_id, telefone):
    """Roda dentro da trava de escrita de criar_agendamento."""
    abertas = conn.execute(
        "SELECT telefone FROM appointments WHERE petshop_id = ? AND origem = 'Site' AND data >= ?"
        " AND (status IS NULL OR status = 'Confirmado')",
        (petshop_id, datetime.now(APP_TIMEZONE).date().isoformat()),
    ).fetchall()
    alvo = telefone_normalizado(telefone)
    if sum(telefone_normalizado(r["telefone"]) == alvo for r in abertas) >= RESERVAS_ABERTAS_POR_TELEFONE:
        raise LimiteExcedido("Este WhatsApp já atingiu o limite de reservas em aberto. Fale com a loja para agendar mais.")

    agora, chave = time.time(), chave_visitante(petshop_id)
    conn.execute("DELETE FROM reservas_recentes WHERE quando < ?", (agora - 3600,))
    recentes = conn.execute("SELECT COUNT(*) AS n FROM reservas_recentes WHERE chave = ?", (chave,)).fetchone()["n"]
    if recentes >= RESERVAS_POR_IP_HORA:
        raise LimiteExcedido("Muitas reservas seguidas nesta conexão. Tente mais tarde ou fale com a loja.")
    conn.execute("INSERT INTO reservas_recentes (chave, quando) VALUES (?, ?)", (chave, agora))


def minutos(hora):
    h, m = hora.split(":")
    return int(h) * 60 + int(m)


def achar_servico(cfg, nome):
    return next((s for s in cfg["servicos"] if s["nome"] == nome), None)


def ocupacao_do_dia(conn, cfg, petshop_id, dia, ignorar_id=None):
    """Intervalos (início, fim) em minutos dos atendimentos ativos do dia."""
    rows = conn.execute(
        "SELECT id, hora, servico, duracao FROM appointments"
        " WHERE petshop_id = ? AND data = ? AND (status IS NULL OR status != 'Cancelado')",
        (petshop_id, dia),
    ).fetchall()
    intervalos = []
    for row in rows:
        if row["id"] == ignorar_id:
            continue
        try:
            inicio = minutos(normalizar_hora(row["hora"]))
        except ValueError:
            continue
        # Registros antigos não têm duração gravada: usa a do serviço.
        servico = achar_servico(cfg, row["servico"])
        duracao = row["duracao"] or (servico["duracao"] if servico else DURACAO_PADRAO)
        intervalos.append((inicio, inicio + duracao))
    return intervalos


def tem_vaga(intervalos, hora, duracao, capacidade):
    inicio = minutos(hora)
    fim = inicio + duracao
    # O pico de atendimentos simultâneos só muda no início de algum deles.
    pontos = [inicio] + [i for i, _ in intervalos if inicio < i < fim]
    return all(sum(i <= p < f for i, f in intervalos) < capacidade for p in pontos)


def motivo_dia_fechado(cfg, dia):
    # Python: segunda=0; configuração (JavaScript): domingo=0.
    if (date.fromisoformat(dia).weekday() + 1) % 7 in cfg["diasFechados"] or dia in cfg["bloqueios"]["datas"]:
        return "A loja não atende nesta data. Escolha outro dia."
    return None


def ja_passou(dia, hora):
    return f"{dia} {hora}" <= datetime.now(APP_TIMEZONE).strftime("%Y-%m-%d %H:%M")


def validar_regras_portal(cfg, dia, hora):
    if ja_passou(dia, hora):
        raise ValueError("Este horário já passou. Escolha outro.")
    if date.fromisoformat(dia) > datetime.now(APP_TIMEZONE).date() + timedelta(days=DIAS_MAX_ANTECEDENCIA):
        raise ValueError("Data muito distante. Escolha outra.")
    if motivo_dia_fechado(cfg, dia):
        raise ValueError(motivo_dia_fechado(cfg, dia))
    if hora not in cfg["horarios"]:
        raise ValueError("A loja não atende neste horário.")


def criar_agendamento(petshop_id, dados, origem, portal=False):
    """Valida e grava dentro de uma trava de escrita, para não haver reserva dupla."""
    dados = {**dados, "data": normalizar_data(dados["data"]), "hora": normalizar_hora(dados["hora"])}
    request_id = texto(dados.get("request_id"), 64) or None
    conn = get_db()
    try:
        travar(conn, petshop_id)
        if request_id:
            # Reenvio da mesma tentativa (ex.: resposta perdida na rede) devolve a reserva já feita.
            existente = conn.execute(
                "SELECT * FROM appointments WHERE petshop_id = ? AND request_id = ?", (petshop_id, request_id)
            ).fetchone()
            if existente:
                return dict(existente)
        cfg = carregar_config(conn, petshop_id)
        servico = achar_servico(cfg, dados["servico"])
        if not servico:
            raise ValueError("Serviço não encontrado. Atualize a página e escolha de novo.")
        if portal:
            validar_regras_portal(cfg, dados["data"], dados["hora"])
        intervalos = ocupacao_do_dia(conn, cfg, petshop_id, dados["data"])
        if not tem_vaga(intervalos, dados["hora"], servico["duracao"], cfg["capacidade"]):
            raise Conflito
        if portal:
            conferir_limites_portal(conn, petshop_id, dados["telefone"])
        novo = {
            "id": str(uuid.uuid4()),
            "petshop_id": petshop_id,
            "data": dados["data"],
            "hora": dados["hora"],
            "pet": dados["pet"],
            "tutor": dados["tutor"],
            "telefone": dados["telefone"],
            "servico": servico["nome"],
            "preco": servico["preco"],
            "duracao": servico["duracao"],
            "status": "Confirmado",
            "origem": origem,
            "codigo": f"#PET-{uuid.uuid4().hex[:4].upper()}",
            "request_id": request_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        conn.execute(
            f"INSERT INTO appointments ({', '.join(novo)}) VALUES ({', '.join('?' * len(novo))})",
            tuple(novo.values()),
        )
        conn.commit()
        return novo
    finally:
        conn.close()


def horarios_indisponiveis(petshop_id, portal):
    dia = normalizar_data(request.args.get("data"))
    conn = get_db()
    try:
        cfg = carregar_config(conn, petshop_id)
        intervalos = ocupacao_do_dia(conn, cfg, petshop_id, dia)
    finally:
        conn.close()
    servico = achar_servico(cfg, texto(request.args.get("servico")))
    duracao = servico["duracao"] if servico else min(s["duracao"] for s in cfg["servicos"])
    fechado = bool(motivo_dia_fechado(cfg, dia))
    ocupados = [
        h for h in cfg["horarios"]
        if (portal and (fechado or ja_passou(dia, h))) or not tem_vaga(intervalos, h, duracao, cfg["capacidade"])
    ]
    return {
        "petshop_id": petshop_id, "data": dia, "fechado": fechado, "ocupados": ocupados,
        "livres": [h for h in cfg["horarios"] if h not in ocupados],
    }


def init_db():
    conn = get_db()
    travar(conn, "init_db")  # várias instâncias podem subir ao mesmo tempo
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS petshops (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            slug TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL,
            petshop_id TEXT,
            selected_petshop_id TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (petshop_id) REFERENCES petshops(id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS petshop_settings (
            id TEXT PRIMARY KEY,
            petshop_id TEXT NOT NULL UNIQUE,
            config_json TEXT NOT NULL,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (petshop_id) REFERENCES petshops(id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS appointments (
            id TEXT PRIMARY KEY,
            petshop_id TEXT NOT NULL,
            data TEXT NOT NULL,
            hora TEXT NOT NULL,
            pet TEXT NOT NULL,
            tutor TEXT NOT NULL,
            telefone TEXT,
            servico TEXT,
            preco DOUBLE PRECISION,
            duracao INTEGER,
            request_id TEXT,
            status TEXT,
            origem TEXT,
            codigo TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (petshop_id) REFERENCES petshops(id)
        )
        """
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS login_falhas (chave TEXT NOT NULL, quando DOUBLE PRECISION NOT NULL)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS reservas_recentes (chave TEXT NOT NULL, quando DOUBLE PRECISION NOT NULL)"
    )
    if not DATABASE_URL:
        # Bancos SQLite criados por versões antigas.
        colunas = {row["name"] for row in conn.execute("PRAGMA table_info(appointments)")}
        if "duracao" not in colunas:
            conn.execute("ALTER TABLE appointments ADD COLUMN duracao INTEGER")
        if "request_id" not in colunas:
            conn.execute("ALTER TABLE appointments ADD COLUMN request_id TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_agenda_dia ON appointments (petshop_id, data)")

    petshop_row = conn.execute("SELECT id FROM petshops ORDER BY created_at ASC LIMIT 1").fetchone()
    if not petshop_row:
        petshop_id = str(uuid.uuid4())
        try:
            slug = gerar_slug(DEFAULT_PETSHOP_NAME)
        except ValueError:
            slug = "minha-loja"
        conn.execute(
            "INSERT INTO petshops (id, name, slug, created_at) VALUES (?, ?, ?, ?)",
            (petshop_id, DEFAULT_PETSHOP_NAME, slug, datetime.now(timezone.utc).isoformat()),
        )
    else:
        petshop_id = petshop_row["id"]

    admins = conn.execute("SELECT email, password_hash FROM users WHERE role = 'super_admin'").fetchall()
    for admin in admins:
        if any(senha_confere(s, admin["password_hash"]) for s in SENHAS_INSEGURAS):
            print("ATENÇÃO: há um super admin com senha padrão conhecida. Troque-a no painel.", file=sys.stderr)

    user_row = conn.execute("SELECT id FROM users WHERE email = ?", (DEFAULT_ADMIN_EMAIL,)).fetchone()
    if not user_row and (DEFAULT_ADMIN_EMAIL or not admins):
        erro = validar_senha_nova(DEFAULT_ADMIN_PASSWORD)
        if not DEFAULT_ADMIN_EMAIL or erro or DEFAULT_ADMIN_PASSWORD in SENHAS_INSEGURAS:
            conn.close()
            raise ConfiguracaoInvalida(
                "Defina ADMIN_EMAIL e uma ADMIN_PASSWORD própria (8+ caracteres) para criar o primeiro acesso."
            )
        password_hash = bcrypt.hashpw(DEFAULT_ADMIN_PASSWORD.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
        conn.execute(
            """
            INSERT INTO users (id, name, email, password_hash, role, petshop_id, selected_petshop_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                "Admin Master",
                DEFAULT_ADMIN_EMAIL,
                password_hash,
                "super_admin",
                petshop_id,
                petshop_id,
                datetime.now(timezone.utc).isoformat(),
            ),
        )

    conn.commit()
    conn.close()


def create_user_record(name, email, password, role, petshop_id=None):
    conn = get_db()
    existing = conn.execute("SELECT id FROM users WHERE email = ?", (email.lower(),)).fetchone()
    if existing:
        conn.close()
        raise ValueError("Usuário já existe.")

    password_hash = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
    user_id = str(uuid.uuid4())
    conn.execute(
        """
        INSERT INTO users (id, name, email, password_hash, role, petshop_id, selected_petshop_id, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (user_id, name, email.lower(), password_hash, role, petshop_id, petshop_id, datetime.now(timezone.utc).isoformat()),
    )
    conn.commit()
    conn.close()
    return user_id


def decode_token(token):
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        return payload
    except Exception:
        return None


def get_current_user_from_request():
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        return None
    token = auth_header.split(" ", 1)[1]
    payload = decode_token(token)
    if not payload:
        return None

    conn = get_db()
    user = conn.execute("SELECT * FROM users WHERE id = ?", (payload.get("sub"),)).fetchone()
    conn.close()
    if not user:
        return None
    return dict(user)


def user_has_access(user, petshop_id):
    if not petshop_id:
        return True
    if user["role"] == "super_admin":
        return True
    if user["petshop_id"] == petshop_id:
        return True
    return False


@app.route("/api/health", methods=["GET"])
def health():
    return jsonify({"ok": True, "service": "lavapet-saas", "timestamp": datetime.now(timezone.utc).isoformat()})


@app.route("/api/auth/login", methods=["POST"])
def login():
    data = corpo_json()
    email = texto(data.get("email"), 254).lower()
    password = data.get("password") or ""

    if not email or not password:
        return jsonify({"error": "Email e senha obrigatórios."}), 400

    chave = f"{email}|{request.remote_addr}"
    agora = time.time()
    conn = get_db()
    try:
        conn.execute("DELETE FROM login_falhas WHERE quando < ?", (agora - LOGIN_JANELA_SEGUNDOS,))
        # Conta a tentativa antes de conferir a senha, para que chamadas simultâneas não furem o limite.
        conn.execute("INSERT INTO login_falhas (chave, quando) VALUES (?, ?)", (chave, agora))
        conn.commit()
        tentativas = conn.execute("SELECT COUNT(*) AS n FROM login_falhas WHERE chave = ?", (chave,)).fetchone()["n"]
        if tentativas > LOGIN_MAX_FALHAS:
            return jsonify({"error": "Muitas tentativas. Aguarde 15 minutos e tente de novo."}), 429
        user = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        if not user or not senha_confere(password, user["password_hash"]):
            return jsonify({"error": "Credenciais inválidas."}), 401
        conn.execute("DELETE FROM login_falhas WHERE chave = ?", (chave,))
        conn.commit()
    finally:
        conn.close()

    petshops = []
    conn = get_db()
    if user["role"] == "super_admin":
        rows = conn.execute("SELECT * FROM petshops ORDER BY name ASC").fetchall()
    else:
        rows = conn.execute("SELECT * FROM petshops WHERE id = ? ORDER BY name ASC", (user["petshop_id"],)).fetchall()
    for row in rows:
        petshops.append(dict(row))
    conn.close()

    selected_petshop_id = user["selected_petshop_id"] or (petshops[0]["id"] if petshops else None)
    token = jwt.encode({
        "sub": user["id"],
        "role": user["role"],
        "selected_petshop_id": selected_petshop_id,
        "exp": datetime.now(timezone.utc) + timedelta(hours=8)
    }, JWT_SECRET, algorithm=JWT_ALGORITHM)

    return jsonify({
        "token": token,
        "user": {
            "id": user["id"],
            "name": user["name"],
            "email": user["email"],
            "role": user["role"],
            "petshop_id": user["petshop_id"],
            "selected_petshop_id": selected_petshop_id,
        },
        "petshops": petshops,
    })


@app.route("/api/auth/select-petshop", methods=["POST"])
def select_petshop():
    user = get_current_user_from_request()
    if not user:
        return jsonify({"error": "Token inválido."}), 401

    data = corpo_json()
    petshop_id = data.get("petshop_id")
    if not petshop_id:
        return jsonify({"error": "petshop_id obrigatório."}), 400

    if user["role"] != "super_admin" and user["petshop_id"] != petshop_id:
        return jsonify({"error": "Você não tem acesso a este petshop."}), 403

    conn = get_db()
    exists = conn.execute("SELECT id FROM petshops WHERE id = ?", (petshop_id,)).fetchone()
    if not exists:
        conn.close()
        return jsonify({"error": "Petshop não encontrado."}), 404

    conn.execute("UPDATE users SET selected_petshop_id = ? WHERE id = ?", (petshop_id, user["id"]))
    conn.commit()
    conn.close()

    return jsonify({"ok": True, "selected_petshop_id": petshop_id})


@app.route("/api/me", methods=["GET"])
def me():
    user = get_current_user_from_request()
    if not user:
        return jsonify({"error": "Token inválido."}), 401

    conn = get_db()
    if user["role"] == "super_admin":
        petshops = conn.execute("SELECT * FROM petshops ORDER BY name ASC").fetchall()
    else:
        petshops = conn.execute("SELECT * FROM petshops WHERE id = ? ORDER BY name ASC", (user["petshop_id"],)).fetchall()
    conn.close()

    return jsonify({
        "user": {
            "id": user["id"],
            "name": user["name"],
            "email": user["email"],
            "role": user["role"],
            "petshop_id": user["petshop_id"],
            "selected_petshop_id": user["selected_petshop_id"],
        },
        "petshops": [dict(row) for row in petshops],
    })


@app.route("/api/petshops", methods=["GET", "POST"])
def petshops():
    user = get_current_user_from_request()
    if not user:
        return jsonify({"error": "Token inválido."}), 401

    if request.method == "GET":
        conn = get_db()
        if user["role"] == "super_admin":
            rows = conn.execute("SELECT * FROM petshops ORDER BY name ASC").fetchall()
        else:
            rows = conn.execute("SELECT * FROM petshops WHERE id = ? ORDER BY name ASC", (user["petshop_id"],)).fetchall()
        varias = varias_lojas(conn)
        conn.close()
        return jsonify({"petshops": [dict(row) for row in rows], "multi_loja": varias})

    if user["role"] != "super_admin":
        return jsonify({"error": "Apenas super admin pode criar petshop."}), 403
    if not MULTI_LOJA:
        return jsonify({"error": "Esta instalação atende uma loja só."}), 403

    data = corpo_json()
    name = texto(data.get("name"))
    if not name:
        return jsonify({"error": "Informe o nome da loja."}), 400
    petshop_id = str(uuid.uuid4())
    conn = get_db()
    try:
        slug = gerar_slug(data.get("slug") or name)
        conn.execute(
            "INSERT INTO petshops (id, name, slug, created_at) VALUES (?, ?, ?, ?)",
            (petshop_id, name, slug, datetime.now(timezone.utc).isoformat()),
        )
        conn.commit()
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except ERROS_INTEGRIDADE:
        return jsonify({"error": f"O endereço '{slug}' já está em uso. Escolha outro."}), 409
    finally:
        conn.close()
    return jsonify({"ok": True, "petshop": {"id": petshop_id, "name": name, "slug": slug}}), 201


@app.route("/api/petshops/<petshop_id>", methods=["PUT"])
def petshop_by_id(petshop_id):
    user = get_current_user_from_request()
    if not user:
        return jsonify({"error": "Token inválido."}), 401
    if user["role"] != "super_admin":
        return jsonify({"error": "Apenas o super admin pode mudar o endereço da loja."}), 403
    conn = get_db()
    try:
        slug = gerar_slug(corpo_json().get("slug"))
        mudou = conn.execute("UPDATE petshops SET slug = ? WHERE id = ?", (slug, petshop_id)).rowcount
        conn.commit()
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except ERROS_INTEGRIDADE:
        return jsonify({"error": f"O endereço '{slug}' já está em uso. Escolha outro."}), 409
    finally:
        conn.close()
    if not mudou:
        return jsonify({"error": "Loja não encontrada."}), 404
    return jsonify({"ok": True, "petshop": {"id": petshop_id, "slug": slug}})


@app.route("/api/users", methods=["GET", "POST"])
def users():
    user = get_current_user_from_request()
    if not user:
        return jsonify({"error": "Token inválido."}), 401

    if request.method == "GET":
        petshop_id = request.args.get("petshop_id")
        if not pode_administrar(user) or (user["role"] != "super_admin" and user["petshop_id"] != petshop_id):
            return jsonify({"error": "Apenas o administrador pode ver os usuários."}), 403

        campos = "id, name, email, role, petshop_id, created_at"  # nunca o password_hash
        conn = get_db()
        if petshop_id:
            rows = conn.execute(f"SELECT {campos} FROM users WHERE petshop_id = ? ORDER BY name ASC", (petshop_id,)).fetchall()
        else:
            rows = conn.execute(f"SELECT {campos} FROM users ORDER BY name ASC").fetchall()
        conn.close()
        return jsonify({"users": [dict(row) for row in rows]})

    if not pode_administrar(user):
        return jsonify({"error": "Sem permissão para criar usuários."}), 403

    data = corpo_json()
    name = texto(data.get("name"))
    email = texto(data.get("email"), 254).lower()
    password = data.get("password") or ""
    role = (texto(data.get("role")) or "funcionario").lower()
    petshop_id = data.get("petshop_id") or user.get("selected_petshop_id") or user.get("petshop_id")

    if not name or not email:
        return jsonify({"error": "Nome e email são obrigatórios."}), 400
    erro = validar_senha_nova(password)
    if erro:
        return jsonify({"error": erro}), 400

    allowed_roles = {"admin_petshop", "funcionario"}
    if user["role"] == "super_admin":
        allowed_roles.add("super_admin")
    if role not in allowed_roles:
        return jsonify({"error": "Role inválida."}), 400

    if user["role"] != "super_admin" and user["petshop_id"] != petshop_id:
        return jsonify({"error": "Você só pode criar usuários do seu petshop."}), 403

    try:
        user_id = create_user_record(name, email, password, role, petshop_id)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 409

    return jsonify({"ok": True, "user": {"id": user_id, "name": name, "email": email, "role": role, "petshop_id": petshop_id}}), 201


@app.route("/api/auth/change-password", methods=["POST"])
def change_password():
    user = get_current_user_from_request()
    if not user:
        return jsonify({"error": "Token inválido."}), 401

    data = corpo_json()
    current_password = data.get("current_password") or ""
    new_password = data.get("new_password") or ""
    erro = validar_senha_nova(new_password)
    if erro:
        return jsonify({"error": erro}), 400
    if not senha_confere(current_password, user["password_hash"]):
        return jsonify({"error": "Senha atual incorreta."}), 400

    password_hash = bcrypt.hashpw(new_password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
    conn = get_db()
    conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (password_hash, user["id"]))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/config", methods=["GET", "POST"])
def config_endpoint():
    user = get_current_user_from_request()
    if not user:
        return jsonify({"error": "Token inválido."}), 401

    petshop_id = request.args.get("petshop_id") or corpo_json().get("petshop_id") or user.get("selected_petshop_id") or user.get("petshop_id")
    if not petshop_id:
        return jsonify({"error": "petshop_id obrigatório."}), 400

    if user["role"] != "super_admin" and user["petshop_id"] != petshop_id:
        return jsonify({"error": "Sem acesso a este petshop."}), 403

    conn = get_db()
    try:
        if request.method == "GET":
            return jsonify({"config": carregar_config(conn, petshop_id)})

        if not pode_administrar(user):
            return jsonify({"error": "Apenas o administrador pode alterar a configuração."}), 403
        config = corpo_json().get("config")
        if not isinstance(config, dict):
            return jsonify({"error": "Configuração inválida."}), 400
        try:
            novo = normalizar_config(config, estrito=True)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        travar(conn, petshop_id)
        novo["configurado"] = True  # a primeira gravação abre o portal da loja
        # Os bloqueios têm endpoint próprio; uma tela desatualizada não pode apagá-los.
        novo["bloqueios"] = carregar_config(conn, petshop_id)["bloqueios"]
        gravar_config(conn, petshop_id, novo)
        conn.commit()
        return jsonify({"ok": True, "petshop_id": petshop_id, "config": novo})
    finally:
        conn.close()


@app.route("/api/bloqueios", methods=["POST"])
def bloqueios_endpoint():
    user = get_current_user_from_request()
    if not user:
        return jsonify({"error": "Token inválido."}), 401
    data = corpo_json()
    petshop_id = data.get("petshop_id") or user.get("selected_petshop_id") or user.get("petshop_id")
    if not petshop_id or not pode_administrar(user) or not user_has_access(user, petshop_id):
        return jsonify({"error": "Apenas o administrador pode bloquear datas."}), 403
    try:
        dia = normalizar_data(data.get("data"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    conn = get_db()
    try:
        travar(conn, petshop_id)
        cfg = carregar_config(conn, petshop_id)
        datas = set(cfg["bloqueios"]["datas"])
        datas.discard(dia) if data.get("bloqueado") is False else datas.add(dia)
        cfg["bloqueios"] = {"datas": sorted(datas)}
        gravar_config(conn, petshop_id, cfg)
        conn.commit()
        return jsonify({"ok": True, "bloqueios": cfg["bloqueios"]})
    finally:
        conn.close()


@app.route("/api/slots", methods=["GET"])
def slots():
    user = get_current_user_from_request()
    if not user:
        return jsonify({"error": "Token inválido."}), 401
    petshop_id = request.args.get("petshop_id") or user.get("selected_petshop_id") or user.get("petshop_id")
    if not petshop_id or not user_has_access(user, petshop_id):
        return jsonify({"error": "Sem acesso a este petshop."}), 403
    try:
        return jsonify(horarios_indisponiveis(petshop_id, portal=False))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/appointments", methods=["GET", "POST"])
def appointments():
    user = get_current_user_from_request()
    if not user:
        return jsonify({"error": "Token inválido."}), 401

    petshop_id = request.args.get("petshop_id") or corpo_json().get("petshop_id") or user.get("selected_petshop_id") or user.get("petshop_id")
    if not petshop_id:
        return jsonify({"error": "petshop_id obrigatório."}), 400

    if user["role"] != "super_admin" and user["petshop_id"] != petshop_id:
        return jsonify({"error": "Sem acesso a este petshop."}), 403

    if request.method == "GET":
        conn = get_db()
        rows = conn.execute(
            "SELECT * FROM appointments WHERE petshop_id = ? ORDER BY data ASC, hora ASC",
            (petshop_id,),
        ).fetchall()
        conn.close()
        return jsonify({"appointments": [dict(row) for row in rows]})

    return responder_criacao(petshop_id, corpo_json(), origem="Balcão / Telefone")


def responder_criacao(petshop_id, data, origem, portal=False):
    dados = {k: texto(data.get(k)) for k in ("data", "hora", "pet", "tutor", "servico", "telefone", "request_id")}
    missing = [k for k in ("data", "hora", "pet", "tutor", "servico") if not dados[k]]
    if missing:
        return jsonify({"error": "Campos obrigatórios ausentes: " + ", ".join(missing)}), 400
    if portal and not 10 <= len(re.sub(r"\D", "", dados["telefone"])) <= 13:
        return jsonify({"error": "Informe um WhatsApp válido, com DDD."}), 400
    raca = texto(data.get("raca"))
    if raca:
        dados["pet"] = f"{dados['pet']} ({raca})"
    try:
        novo = criar_agendamento(petshop_id, dados, origem, portal)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Conflito:
        return jsonify({"error": "Horário já reservado. Escolha outro."}), 409
    except LimiteExcedido as exc:
        return jsonify({"error": str(exc)}), 429
    campos = ("id", "petshop_id", "codigo", "pet", "servico", "preco", "duracao", "data", "hora", "status", "origem")
    return jsonify({"ok": True, "appointment": {k: novo[k] for k in campos}}), 201


@app.route("/api/appointments/<appointment_id>", methods=["PUT", "DELETE"])
def appointment_by_id(appointment_id):
    user = get_current_user_from_request()
    if not user:
        return jsonify({"error": "Token inválido."}), 401

    conn = get_db()
    existing = conn.execute("SELECT * FROM appointments WHERE id = ?", (appointment_id,)).fetchone()
    if not existing:
        conn.close()
        return jsonify({"error": "Agendamento não encontrado."}), 404

    if user["role"] != "super_admin" and user["petshop_id"] != existing["petshop_id"]:
        conn.close()
        return jsonify({"error": "Sem acesso a este petshop."}), 403

    if request.method == "DELETE":
        conn.execute("DELETE FROM appointments WHERE id = ?", (appointment_id,))
        conn.commit()
        conn.close()
        return jsonify({"ok": True, "deleted": appointment_id})

    data = corpo_json()
    mudancas = {k: texto(data[k]) for k in ("data", "hora", "pet", "tutor", "telefone", "servico", "status") if k in data}
    try:
        if not mudancas:
            raise ValueError("Nenhum campo para atualizar.")
        if any(not mudancas[k] for k in ("pet", "tutor") if k in mudancas):
            raise ValueError("Pet e tutor não podem ficar vazios.")
        if mudancas.get("status", "Confirmado") not in STATUS_VALIDOS:
            raise ValueError("Status inválido.")
        if "data" in mudancas:
            mudancas["data"] = normalizar_data(mudancas["data"])
        if "hora" in mudancas:
            mudancas["hora"] = normalizar_hora(mudancas["hora"])

        travar(conn, existing["petshop_id"])
        existing = conn.execute("SELECT * FROM appointments WHERE id = ?", (appointment_id,)).fetchone()
        if not existing:
            return jsonify({"error": "Agendamento não encontrado."}), 404
        final = {**dict(existing), **mudancas}
        cfg = carregar_config(conn, existing["petshop_id"])
        servico = achar_servico(cfg, final["servico"])
        if final["servico"] != existing["servico"]:
            if not servico:
                raise ValueError("Serviço não encontrado.")
            mudancas["preco"], mudancas["duracao"] = servico["preco"], servico["duracao"]
            final.update(mudancas)
        ocupa_outro_espaco = any(final[k] != existing[k] for k in ("data", "hora", "servico"))
        reativado = existing["status"] == "Cancelado" and final["status"] != "Cancelado"
        if final["status"] != "Cancelado" and (ocupa_outro_espaco or reativado):
            duracao = final["duracao"] or (servico["duracao"] if servico else DURACAO_PADRAO)
            intervalos = ocupacao_do_dia(conn, cfg, existing["petshop_id"], final["data"], ignorar_id=appointment_id)
            if not tem_vaga(intervalos, final["hora"], duracao, cfg["capacidade"]):
                return jsonify({"error": "Horário já reservado. Escolha outro."}), 409
        conn.execute(
            f"UPDATE appointments SET {', '.join(f'{k} = ?' for k in mudancas)} WHERE id = ?",
            (*mudancas.values(), appointment_id),
        )
        conn.commit()
        return jsonify({"ok": True, "updated": appointment_id})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    finally:
        conn.close()


_db_pronto = False
_db_trava = threading.Lock()


@app.before_request
def ensure_db_ready():
    global _db_pronto
    if not _db_pronto:
        with _db_trava:
            if not _db_pronto:
                init_db()
                _db_pronto = True


# =====================================================
# PORTAL DO CLIENTE: endpoints públicos, sem login.
# A loja vem em ?loja=<slug>. Sem ela, só respondem se
# houver uma única loja: nunca se adivinha de quem é a reserva.
# =====================================================

class LojaIndisponivel(Exception):
    def __init__(self, mensagem, status):
        super().__init__(mensagem)
        self.status = status


@app.errorhandler(LojaIndisponivel)
def _loja_indisponivel(exc):
    return jsonify({"error": str(exc)}), exc.status


def loja_publica():
    slug = texto(request.args.get("loja")).lower()
    conn = get_db()
    try:
        if slug:
            row = conn.execute("SELECT id, slug FROM petshops WHERE slug = ?", (slug,)).fetchone()
            if not row:
                raise LojaIndisponivel("Loja não encontrada. Confira o endereço com a loja.", 404)
        else:
            rows = conn.execute("SELECT id, slug FROM petshops LIMIT 2").fetchall()
            if len(rows) != 1:
                raise LojaIndisponivel("Abra o agendamento pelo endereço da sua loja.", 400)
            row = rows[0]
        cfg = carregar_config(conn, row["id"])
    finally:
        conn.close()
    if not cfg["configurado"]:
        # Serviços e preços ainda são os de exemplo: não podem ser oferecidos a clientes.
        raise LojaIndisponivel("Esta loja ainda está preparando a agenda online. Volte em breve.", 403)
    return row["id"], row["slug"], cfg


@app.route("/api/public/config", methods=["GET"])
def public_config():
    petshop_id, slug, cfg = loja_publica()
    return jsonify({"petshop_id": petshop_id, "slug": slug, "config": cfg})


@app.route("/api/public/slots", methods=["GET"])
def public_slots():
    petshop_id, _, _ = loja_publica()
    try:
        return jsonify(horarios_indisponiveis(petshop_id, portal=True))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/public/appointments", methods=["POST"])
def public_create_appointment():
    petshop_id, _, _ = loja_publica()
    return responder_criacao(petshop_id, corpo_json(), origem="Site", portal=True)


# Páginas e arquivos do front: só o que está nas listas do topo do arquivo.
@app.route("/")
def _serve_portal():
    conn = get_db()
    varias = len(conn.execute("SELECT 1 FROM petshops LIMIT 2").fetchall()) > 1
    conn.close()
    if varias:
        return redirect("/sobre")
    return send_from_directory(BASE_DIR, "preview.html")


@app.route("/<path:filename>")
def _serve_static(filename):
    arquivo = PAGINAS.get(filename, filename)
    if arquivo == "landing.html":
        # A página de planos só faz sentido para quem vende o sistema a várias lojas.
        conn = get_db()
        varias = varias_lojas(conn)
        conn.close()
        if not varias:
            return redirect("/")
    if arquivo in ARQUIVOS_PUBLICOS:
        return send_from_directory(BASE_DIR, arquivo)
    # Endereço de loja: /patinhas. O portal lê o slug da URL e avisa se a loja não existir.
    slug = filename.strip("/").lower()
    if not re.fullmatch(r"[a-z0-9-]+", slug) or slug == "api":
        return jsonify({"error": "Rota não encontrada."}), 404
    if slug != filename:
        return redirect(f"/{slug}")
    conn = get_db()
    existe = conn.execute("SELECT 1 FROM petshops WHERE slug = ?", (slug,)).fetchone()
    conn.close()
    return send_from_directory(BASE_DIR, "preview.html"), 200 if existe else 404


if __name__ == "__main__":
    try:
        init_db()
    except ConfiguracaoInvalida as exc:
        sys.exit(str(exc))
    if os.getenv("APP_DEBUG") == "1":
        # O depurador executa código: só pode escutar nesta máquina.
        app.run(host="127.0.0.1", port=APP_PORT, debug=True)
    else:
        from waitress import serve

        print(f"Lava Pet em http://127.0.0.1:{APP_PORT}/ (painel em /admin)")
        serve(app, host="0.0.0.0", port=APP_PORT)
