"""Testes do backend: segurança e regras da agenda.

Rodar: python -m unittest discover -s tests
Com TEST_DATABASE_URL roda em Postgres. O banco é APAGADO a cada teste, por isso o nome precisa terminar em _teste.
"""
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
TMP = tempfile.TemporaryDirectory()
AMBIENTE = {
    "JWT_SECRET": "segredo-somente-para-testes-0123456789",
    "ADMIN_EMAIL": "gestor@teste.local",
    "ADMIN_PASSWORD": "senha-de-teste",
    "DEFAULT_PETSHOP_NAME": "Loja Teste",
    "CORS_ORIGINS": "",
    "TRUST_PROXY": "",
    "VERCEL": "",
    "RENDER": "",
    "MULTI_LOJA": "",
    "DATABASE_URL": os.getenv("TEST_DATABASE_URL", ""),
}
if AMBIENTE["DATABASE_URL"] and not AMBIENTE["DATABASE_URL"].split("?")[0].endswith("_teste"):
    sys.exit("TEST_DATABASE_URL precisa apontar para um banco com nome terminado em _teste.")
os.environ.update(AMBIENTE, DB_PATH=str(Path(TMP.name) / "teste.db"))
sys.path.insert(0, str(RAIZ))
import server  # noqa: E402

_gensalt = server.bcrypt.gensalt
server.bcrypt.gensalt = lambda: _gensalt(4)  # custo mínimo, só para os testes serem rápidos


def dia_util(semanas=1):
    """Uma quarta-feira futura (a loja padrão fecha no domingo)."""
    hoje = datetime.now(server.APP_TIMEZONE).date()
    return (hoje + timedelta(days=(2 - hoje.weekday()) % 7 + 7 * semanas)).isoformat()


class Base(unittest.TestCase):
    multi_loja = False

    def setUp(self):
        server.MULTI_LOJA = self.multi_loja
        if server.DATABASE_URL:
            conn = server.get_db()
            conn.execute("DROP TABLE IF EXISTS appointments, petshop_settings, users, petshops, login_falhas, reservas_recentes")
            conn.commit()
            conn.close()
        else:
            for sufixo in ("", "-journal"):
                Path(str(server.DB_PATH) + sufixo).unlink(missing_ok=True)
        server._db_pronto = False
        self.c = server.app.test_client()
        self.admin = self.entrar("gestor@teste.local", "senha-de-teste")
        self.dia = dia_util()
        self.assertEqual(self.configurar().status_code, 200)

    def entrar(self, email, senha):
        r = self.c.post("/api/auth/login", json={"email": email, "password": senha})
        self.assertEqual(r.status_code, 200, r.json)
        return {"Authorization": f"Bearer {r.json['token']}"}

    def funcionario(self):
        self.c.post("/api/users", headers=self.admin, json={
            "name": "Func", "email": "func@teste.local", "password": "senha-func", "role": "funcionario"})
        return self.entrar("func@teste.local", "senha-func")

    def reservar(self, cliente=None, **campos):
        dados = {"pet": "Rex", "tutor": "Tutor", "telefone": "(11) 90000-0000", "servico": "Banho",
                 "data": self.dia, "hora": "09:00", **campos}
        return (cliente or self.c).post("/api/public/appointments", json=dados)

    def configurar(self, **campos):
        cfg = self.c.get("/api/config", headers=self.admin).json["config"]
        return self.c.post("/api/config", headers=self.admin, json={"config": {**cfg, **campos}})


class Seguranca(Base):
    def test_so_arquivos_publicos(self):
        for caminho in ("saas.db", ".env", ".env.example", "server.py", ".git/config", "tests/test_server.py",
                        "README.md", "../server.py", "%2e%2e/server.py", "api/nada"):
            self.assertEqual(self.c.get("/" + caminho).status_code, 404, caminho)
        for caminho in ("", "admin", "gestor", "agendar", "privacidade", "script.js", "admin.js",
                        "config.js", "api-config.js", "orbit.css", "preview.html"):
            with self.c.get("/" + caminho) as r:
                self.assertEqual(r.status_code, 200, caminho)

    def test_nao_inicia_com_segredo_inseguro(self):
        for segredo in ("", "curto", "troque-por-uma-chave-longa-e-aleatoria-com-32-plus-caracteres"):
            r = subprocess.run([sys.executable, "-c", "import server"], cwd=RAIZ, capture_output=True,
                               env={**os.environ, "JWT_SECRET": segredo})
            self.assertNotEqual(r.returncode, 0, segredo)

    def test_disco_temporario_exige_postgres(self):
        for hospedagem in ("VERCEL", "RENDER"):
            r = subprocess.run([sys.executable, "-c", "import server"], cwd=RAIZ, capture_output=True, text=True,
                               env={**os.environ, hospedagem: "1", "DATABASE_URL": ""})
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("DATABASE_URL", r.stderr)

    def test_ip_do_visitante_no_render(self):
        visto = []
        wsgi = server.ip_pela_cloudflare(lambda environ, _: visto.append(environ["REMOTE_ADDR"]))
        for cabecalho in ("203.0.113.7", "lixo", None):
            environ = {"REMOTE_ADDR": "10.0.0.1", "HTTP_X_FORWARDED_FOR": "6.6.6.6"}
            if cabecalho:
                environ["HTTP_CF_CONNECTING_IP"] = cabecalho
            wsgi(environ, None)
        self.assertEqual(visto, ["203.0.113.7", "10.0.0.1", "10.0.0.1"])

    def test_loja_unica(self):
        r = self.c.get("/api/petshops", headers=self.admin).json
        self.assertEqual((len(r["petshops"]), r["multi_loja"]), (1, False))
        nova = {"name": "Outra", "slug": "outra"}
        self.assertEqual(self.c.post("/api/petshops", headers=self.admin, json=nova).status_code, 403)
        self.assertEqual(self.c.get("/sobre").headers["Location"], "/")
        self.assertEqual(self.reservar().status_code, 201)

    def test_nao_cria_admin_com_senha_padrao(self):
        for senha in ("", "123456", "troque-por-uma-senha-forte"):
            r = subprocess.run([sys.executable, "-c", "import server; server.init_db()"], cwd=RAIZ, capture_output=True,
                               env={**os.environ, "DATABASE_URL": "", "ADMIN_PASSWORD": senha, "DB_PATH": f"{TMP.name}/novo.db"})
            self.assertNotEqual(r.returncode, 0, senha)

    def test_usuarios_sem_hash(self):
        r = self.c.get("/api/users", headers=self.admin)
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("password_hash", r.get_data(as_text=True))

    def test_funcionario_opera_agenda_mas_nao_administra(self):
        f = self.funcionario()
        loja = self.c.get("/api/me", headers=f).json["user"]["petshop_id"]
        self.assertEqual(self.c.get("/api/appointments", headers=f).status_code, 200)
        self.assertEqual(self.c.get("/api/config", headers=f).status_code, 200)
        self.assertEqual(self.c.post("/api/config", headers=f, json={"config": {"pix": {"chave": "x"}}}).status_code, 403)
        self.assertEqual(self.c.post("/api/bloqueios", headers=f, json={"data": self.dia}).status_code, 403)
        self.assertEqual(self.c.get(f"/api/users?petshop_id={loja}", headers=f).status_code, 403)

    def test_admin_de_loja_nao_acessa_outra(self):
        server.MULTI_LOJA = True
        outra = self.c.post("/api/petshops", headers=self.admin, json={"name": "Outra", "slug": "outra"}).json["petshop"]["id"]
        self.c.post("/api/users", headers=self.admin, json={
            "name": "A", "email": "a@teste.local", "password": "senha-loja", "role": "admin_petshop"})
        a = self.entrar("a@teste.local", "senha-loja")
        for r in (self.c.get(f"/api/config?petshop_id={outra}", headers=a),
                  self.c.get(f"/api/appointments?petshop_id={outra}", headers=a),
                  self.c.get(f"/api/slots?petshop_id={outra}&data={self.dia}", headers=a),
                  self.c.post("/api/bloqueios", headers=a, json={"petshop_id": outra, "data": self.dia})):
            self.assertEqual(r.status_code, 403)

    def test_limite_de_login(self):
        codigos = [self.c.post("/api/auth/login", json={"email": "gestor@teste.local", "password": "x"}).status_code
                   for _ in range(10)]
        self.assertEqual(codigos, [401] * 8 + [429] * 2)
        certo = {"email": "gestor@teste.local", "password": "senha-de-teste"}
        self.assertEqual(self.c.post("/api/auth/login", json=certo).status_code, 429)
        outro_ip = {"REMOTE_ADDR": "10.0.0.9"}
        self.assertEqual(self.c.post("/api/auth/login", json=certo, environ_overrides=outro_ip).status_code, 200)

    def test_cors_fechado_e_corpos_estranhos(self):
        r = self.c.get("/api/health", headers={"Origin": "https://exemplo.invalid"})
        self.assertNotIn("Access-Control-Allow-Origin", r.headers)
        for corpo in ([], "x", 1, {"email": [], "password": {}}, {"email": "gestor@teste.local", "password": "x" * 100}):
            self.assertIn(self.c.post("/api/auth/login", json=corpo).status_code, (400, 401))


class Agenda(Base):
    def test_servidor_define_preco_codigo_e_status(self):
        r = self.reservar(preco=-1, codigo="FALSO", status="Concluído", servico="Banho e Tosa")
        self.assertEqual(r.status_code, 201)
        a = r.json["appointment"]
        self.assertEqual((a["preco"], a["duracao"], a["status"], a["origem"]), (90, 90, "Confirmado", "Site"))
        self.assertRegex(a["codigo"], r"^#PET-[0-9A-F]{4}$")

    def test_portal_recusa_dados_invalidos(self):
        domingo = (datetime.fromisoformat(self.dia) + timedelta(days=4)).date().isoformat()
        for campos in ({"data": "2020-01-08"}, {"data": "2027-02-31"}, {"data": "amanhã"}, {"data": domingo},
                       {"data": dia_util(60)}, {"hora": "03:33"}, {"hora": "25:00"}, {"servico": "Inexistente"},
                       {"telefone": "123"}, {"pet": ""}, {"tutor": None}, {"pet": {"a": 1}}):
            self.assertEqual(self.reservar(**campos).status_code, 400, campos)

    def test_duracao_bloqueia_horarios_seguintes_e_anteriores(self):
        self.assertEqual(self.reservar(servico="Banho e Tosa", hora="09:00").status_code, 201)  # até 10:30
        self.assertEqual(self.reservar(hora="10:00").status_code, 409)
        self.assertEqual(self.reservar(servico="Banho e Tosa", hora="08:00").status_code, 409)  # invade 09:00
        self.assertEqual(self.reservar(hora="08:00").status_code, 201)  # termina às 09:00
        self.assertEqual(self.reservar(hora="11:00").status_code, 201)

    def test_slots_batem_com_o_que_a_reserva_aceita(self):
        self.reservar(servico="Banho e Tosa", hora="10:00")
        for servico in ("Banho", "Banho e Tosa"):
            s = self.c.get("/api/public/slots", query_string={"data": self.dia, "servico": servico}).json
            for hora in s["ocupados"]:
                self.assertEqual(self.reservar(servico=servico, hora=hora).status_code, 409, (servico, hora))
        self.assertIn("09:00", s["ocupados"])
        self.assertEqual(self.reservar(servico="Banho e Tosa", hora=s["livres"][0]).status_code, 201)

    def test_capacidade(self):
        self.assertEqual(self.configurar(capacidade=2).status_code, 200)
        self.assertEqual([self.reservar().status_code for _ in range(3)], [201, 201, 409])

    def test_capacidade_conta_pico_e_nao_total(self):
        self.configurar(capacidade=2, servicos=[{"nome": "Curto", "preco": 1, "duracao": 60},
                                                {"nome": "Longo", "preco": 1, "duracao": 120}])
        self.reservar(servico="Curto", hora="09:00")
        self.reservar(servico="Curto", hora="10:00")
        self.assertEqual(self.reservar(servico="Longo", hora="09:00").status_code, 201)
        self.assertEqual(self.reservar(servico="Curto", hora="10:00").status_code, 409)

    def test_reservas_simultaneas(self):
        with ThreadPoolExecutor(12) as ex:
            codigos = list(ex.map(lambda _: self.reservar(server.app.test_client()).status_code, range(12)))
        self.assertEqual(sorted(codigos), [201] + [409] * 11)

    def test_reenvio_nao_duplica_nem_da_conflito(self):
        a, b = self.reservar(request_id="abc"), self.reservar(request_id="abc")
        self.assertEqual((a.status_code, b.status_code), (201, 201))
        self.assertEqual(a.json["appointment"]["id"], b.json["appointment"]["id"])

    def test_limite_por_telefone(self):
        self.configurar(capacidade=50)
        fones = ["(11) 90000-0000", "11900000000", "+55 11 90000-0000", "11 90000 0000", "5511900000000"]
        ids = [self.reservar(telefone=f).json["appointment"]["id"] for f in fones]
        r = self.reservar()
        self.assertEqual(r.status_code, 429)
        self.assertIn("WhatsApp", r.json["error"])
        self.assertEqual(self.reservar(telefone="(11) 90000-0001").status_code, 201)
        self.c.put(f"/api/appointments/{ids[0]}", headers=self.admin, json={"status": "Cancelado"})
        self.assertEqual(self.reservar().status_code, 201)

    def test_limite_por_conexao(self):
        self.configurar(capacidade=50)
        def tentar(i, ip="10.0.0.1", **campos):
            return self.c.post("/api/public/appointments", environ_overrides={"REMOTE_ADDR": ip}, json={
                "pet": "P", "tutor": "T", "telefone": f"119{i:08d}", "servico": "Banho",
                "data": self.dia, "hora": "09:00", **campos}).status_code
        self.assertEqual(tentar(99, hora="03:00"), 400)  # recusada não conta
        self.assertEqual([tentar(i, request_id=f"r{i}") for i in range(11)], [201] * 10 + [429])
        self.assertEqual(tentar(0, request_id="r0"), 201)  # reenvio devolve a mesma reserva
        self.assertEqual(tentar(20, ip="10.0.0.2"), 201)
        # IPv6: trocar de endereço dentro do mesmo /64 não escapa do limite
        self.assertEqual([tentar(30 + i, ip=f"2001:db8::{i + 1:x}") for i in range(11)], [201] * 10 + [429])
        balcao = {"pet": "B", "tutor": "T", "servico": "Banho", "data": self.dia, "hora": "09:00"}
        self.assertEqual(self.c.post("/api/appointments", headers=self.admin, json=balcao,
                                     environ_overrides={"REMOTE_ADDR": "10.0.0.1"}).status_code, 201)
        conn = server.get_db()
        guardado = [dict(r) for r in conn.execute("SELECT * FROM reservas_recentes").fetchall()]
        self.assertNotIn("10.0.0.1", str(guardado))
        conn.execute("UPDATE reservas_recentes SET quando = quando - 3601")
        conn.commit()
        conn.close()
        self.assertEqual(tentar(50), 201)  # libera depois de uma hora

    def test_balcao_respeita_vaga_mas_permite_encaixe(self):
        self.reservar()
        base = {"pet": "B", "tutor": "T", "servico": "Banho", "data": self.dia}
        criar = lambda hora: self.c.post("/api/appointments", headers=self.admin, json={**base, "hora": hora}).status_code
        self.assertEqual(criar("09:30"), 409)
        self.assertEqual(criar("18:30"), 201)

    def test_bloqueio_chega_ao_portal_e_sobrevive_a_config(self):
        r = self.c.post("/api/bloqueios", headers=self.admin, json={"data": self.dia})
        self.assertEqual(r.json["bloqueios"]["datas"], [self.dia])
        self.configurar(bloqueios={"datas": []}, slogan="Novo")
        self.assertEqual(self.c.get("/api/public/config").json["config"]["bloqueios"]["datas"], [self.dia])
        self.assertTrue(self.c.get(f"/api/public/slots?data={self.dia}").json["fechado"])
        self.assertEqual(self.reservar().status_code, 400)
        self.c.post("/api/bloqueios", headers=self.admin, json={"data": self.dia, "bloqueado": False})
        self.assertEqual(self.reservar().status_code, 201)

    def test_reabrir_e_remarcar_conferem_vaga(self):
        a = self.reservar().json["appointment"]["id"]
        put = lambda i, **c: self.c.put(f"/api/appointments/{i}", headers=self.admin, json=c).status_code
        self.assertEqual(put(a, status="Concluído"), 200)
        self.assertEqual(put(a, status="qualquer"), 400)
        self.assertEqual(put(a, status="Cancelado"), 200)
        b = self.reservar().json["appointment"]["id"]
        self.assertEqual(put(a, status="Confirmado"), 409)
        self.assertEqual(put(a, status="Confirmado", hora="14:00"), 200)
        self.assertEqual(put(b, hora="14:00"), 409)
        self.assertEqual(self.c.delete(f"/api/appointments/{b}", headers=self.admin).status_code, 200)

    def test_config_invalida_e_recusada(self):
        servico = {"nome": "X", "preco": 1, "duracao": 60}
        for campos in ({"servicos": [{**servico, "preco": -1}]}, {"servicos": [servico, servico]}, {"servicos": []},
                       {"servicos": [{**servico, "preco": float("nan")}]}, {"corPrimaria": "red;"},
                       {"capacidade": 0}, {"horarios": ["99:00"]}, {"diasFechados": [9]}, {"diasFechados": 1}):
            self.assertEqual(self.configurar(**campos).status_code, 400, campos)

    def test_texto_malicioso_nao_derruba(self):
        r = self.reservar(pet="Re\x00x\ud800 % ? '")
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.json["appointment"]["pet"], "Rex % ? '")

    def test_varias_instancias_subindo_juntas(self):
        with ThreadPoolExecutor(6) as ex:
            list(ex.map(lambda _: server.init_db(), range(6)))
        self.assertEqual(len(self.c.get("/api/petshops", headers=self.admin).json["petshops"]), 1)

    @unittest.skipIf(server.DATABASE_URL, "migração só existe no SQLite")
    def test_banco_antigo_e_migrado(self):
        loja = self.c.get("/api/public/config").json["petshop_id"]
        with server.get_db() as conn:
            conn.execute("DROP INDEX idx_agenda_dia")
            conn.execute("ALTER TABLE appointments DROP COLUMN duracao")
            conn.execute("ALTER TABLE appointments DROP COLUMN request_id")
            conn.execute("INSERT INTO appointments (id, petshop_id, data, hora, pet, tutor, servico) VALUES"
                         " ('antigo', ?, ?, '9:00', 'P', 'T', 'Banho e Tosa')", (loja, self.dia))
            conn.execute("UPDATE petshop_settings SET config_json = ? WHERE petshop_id = ?",
                         ('{"configurado": true, "nome": "Antiga", "corPrimaria": "ruim", "capacidade": null}', loja))
        conn.close()
        server._db_pronto = False
        cfg = self.c.get("/api/public/config").json["config"]
        self.assertEqual((cfg["nome"], cfg["corPrimaria"], cfg["capacidade"]), ("Antiga", "#84364c", 1))
        self.assertEqual(self.reservar(hora="10:00").status_code, 409)


class VariasLojas(Base):
    multi_loja = True

    def setUp(self):
        super().setUp()
        self.a = self.c.get("/api/me", headers=self.admin).json["petshops"][0]
        self.b = self.criar("Patinhas & Cia Ação").json["petshop"]

    def criar(self, name, **campos):
        return self.c.post("/api/petshops", headers=self.admin, json={"name": name, **campos})

    def abrir(self, loja, **campos):
        cfg = self.c.get(f"/api/config?petshop_id={loja['id']}", headers=self.admin).json["config"]
        self.c.post("/api/config", headers=self.admin, json={"petshop_id": loja["id"], "config": {**cfg, **campos}})

    def na_loja(self, slug, **campos):
        return self.c.post(f"/api/public/appointments?loja={slug}", json={
            "pet": "Rex", "tutor": "T", "telefone": "11900000000", "servico": "Banho",
            "data": self.dia, "hora": "09:00", **campos})

    def test_cada_loja_tem_agenda_e_config_proprias(self):
        self.assertEqual((self.a["slug"], self.b["slug"]), ("loja-teste", "patinhas-cia-acao"))
        self.abrir(self.b, servicos=[{"nome": "Banho", "preco": 77, "duracao": 30}])
        self.assertEqual(self.na_loja("loja-teste").json["appointment"]["preco"], 50)
        r = self.na_loja("patinhas-cia-acao")
        self.assertEqual((r.status_code, r.json["appointment"]["preco"]), (201, 77))
        for loja in (self.a, self.b):
            ags = self.c.get(f"/api/appointments?petshop_id={loja['id']}", headers=self.admin).json["appointments"]
            self.assertEqual([x["petshop_id"] for x in ags], [loja["id"]])
        self.assertEqual(self.c.get("/api/public/config?loja=PATINHAS-CIA-ACAO").json["config"]["nome"], "Patinhas & Cia Ação")

    def test_sem_loja_nao_adivinha(self):
        self.abrir(self.b)
        self.assertEqual(self.reservar().status_code, 400)
        self.assertEqual(self.c.get("/api/public/config").status_code, 400)
        self.assertEqual(self.c.get(f"/api/public/slots?data={self.dia}").status_code, 400)
        self.assertEqual(self.na_loja("nao-existe").status_code, 404)

    def test_loja_nao_configurada_fica_fechada(self):
        self.assertEqual(self.na_loja(self.b["slug"]).status_code, 403)
        self.c.post("/api/bloqueios", headers=self.admin, json={"petshop_id": self.b["id"], "data": self.dia})
        self.assertEqual(self.c.get(f"/api/public/config?loja={self.b['slug']}").status_code, 403)
        self.abrir(self.b)
        self.assertEqual(self.c.get(f"/api/public/config?loja={self.b['slug']}").status_code, 200)

    def test_enderecos_invalidos_repetidos_e_mudanca(self):
        self.assertEqual(self.criar("Outra", slug="patinhas cia ação").status_code, 409)
        for slug in ("admin", "API", "sobre", "ab", "!!!"):
            self.assertEqual(self.criar("X", slug=slug).status_code, 400, slug)
        put = lambda loja, slug, h: self.c.put(f"/api/petshops/{loja}", headers=h, json={"slug": slug}).status_code
        self.assertEqual(put(self.b["id"], "loja-teste", self.admin), 409)
        self.assertEqual(put(self.b["id"], "gestor", self.admin), 400)
        self.assertEqual(put("nada", "abcd", self.admin), 404)
        self.assertEqual(put(self.a["id"], "invadida", self.funcionario()), 403)
        self.assertEqual(put(self.a["id"], "nova", self.admin), 200)
        server._db_pronto = False  # reiniciar não pode recriar a loja inicial
        self.assertEqual(len(self.c.get("/api/petshops", headers=self.admin).json["petshops"]), 2)
        self.assertEqual(self.na_loja("nova").status_code, 201)

    def test_paginas(self):
        def ir(caminho):
            with self.c.get(caminho) as r:
                return r.status_code, r.headers.get("Location")
        self.assertEqual(ir("/patinhas-cia-acao"), (200, None))
        self.assertEqual(ir("/Patinhas-Cia-Acao/"), (302, "/patinhas-cia-acao"))
        self.assertEqual(ir("/nao-existe")[0], 404)
        self.assertEqual(ir("/")[1], "/sobre")
        self.assertEqual(ir("/%2Fexemplo.com/")[0], 404)
        self.assertEqual(ir("/api")[0], 404)

    def test_limite_por_conexao_e_de_cada_loja(self):
        self.abrir(self.a, capacidade=50)
        self.abrir(self.b)
        codigos = [self.na_loja("loja-teste", telefone=f"119{i:08d}").status_code for i in range(11)]
        self.assertEqual(codigos[-2:], [201, 429])
        self.assertEqual(self.na_loja(self.b["slug"]).status_code, 201)


if __name__ == "__main__":
    unittest.main()
