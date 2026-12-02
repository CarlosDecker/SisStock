import os
import re
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from hashlib import sha256
from math import ceil
import psycopg
from dotenv import load_dotenv
from psycopg.rows import dict_row
from werkzeug.security import generate_password_hash, check_password_hash

load_dotenv()

PERFIS_GERENCIAVEIS = {
    "Proprietário": ("Administrador", "Operador"),
    "Administrador": ("Operador",),
}
TAMANHO_PAGINA_ESTOQUE = 40
LIMITE_VALOR_MONETARIO = Decimal("99999999.99")
MAX_FALHAS_LOGIN = 5
INTERVALO_LOGIN = timedelta(minutes=15)
HASH_LOGIN_DESCONHECIDO = generate_password_hash(os.urandom(32).hex())


class OperacaoEstoqueInvalida(ValueError):
    pass


def get_connection():
    db_url = os.environ.get("DATABASE_URL")
    if not db_url:
        raise RuntimeError("DATABASE_URL não configurada no ambiente ou no arquivo .env.")
    return psycopg.connect(db_url)


def registrar_auditoria(conn, id_usuario, acao, recurso=None, resultado="sucesso"):
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO auditoria (id_usuario, acao, data_hora, recurso, resultado)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (id_usuario, acao[:100], datetime.now(), recurso, resultado),
        )


def registrar_evento(id_usuario, acao, recurso=None, resultado="sucesso"):
    with get_connection() as conn:
        registrar_auditoria(conn, id_usuario, acao, recurso, resultado)


def inicializar_banco():
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(1364083441)")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS usuario (
                    id SERIAL PRIMARY KEY,
                    nome VARCHAR(100) NOT NULL,
                    login VARCHAR(50) UNIQUE NOT NULL,
                    senha_hash VARCHAR(255) NOT NULL,
                    perfil VARCHAR(20) NOT NULL
                )
                """
            )
            cur.execute("""
                ALTER TABLE usuario
                    ADD COLUMN IF NOT EXISTS ativo BOOLEAN NOT NULL DEFAULT TRUE,
                    ADD COLUMN IF NOT EXISTS trocar_senha BOOLEAN NOT NULL DEFAULT FALSE,
                    ADD COLUMN IF NOT EXISTS versao_sessao INTEGER NOT NULL DEFAULT 0
            """)
            cur.execute("""
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM pg_constraint
                        WHERE conrelid = 'usuario'::regclass AND conname = 'usuario_perfil_valido'
                    ) THEN
                        ALTER TABLE usuario DROP CONSTRAINT IF EXISTS usuario_perfil_check;
                        ALTER TABLE usuario ADD CONSTRAINT usuario_perfil_valido
                            CHECK (perfil IN ('Proprietário', 'Administrador', 'Operador'));
                    END IF;
                END $$
            """)
            cur.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS usuario_proprietario_unico
                ON usuario (perfil) WHERE perfil = 'Proprietário'
            """)
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS produto (
                    id SERIAL PRIMARY KEY,
                    codigo_barras VARCHAR(50) UNIQUE NOT NULL,
                    descricao VARCHAR(150) NOT NULL,
                    categoria VARCHAR(50) NOT NULL DEFAULT 'Geral',
                    preco_venda NUMERIC(10, 2) NOT NULL DEFAULT 0.00,
                    estoque_minimo INTEGER NOT NULL DEFAULT 5,
                    status BOOLEAN NOT NULL DEFAULT TRUE
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS lote (
                    id SERIAL PRIMARY KEY,
                    id_produto INTEGER NOT NULL REFERENCES produto(id),
                    quantidade_inicial INTEGER NOT NULL CHECK (quantidade_inicial > 0),
                    quantidade_atual INTEGER NOT NULL CHECK (quantidade_atual >= 0),
                    custo_unitario NUMERIC(10, 2) NOT NULL CHECK (custo_unitario >= 0),
                    data_entrada TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS venda (
                    id SERIAL PRIMARY KEY,
                    id_usuario INTEGER NOT NULL REFERENCES usuario(id),
                    valor_total NUMERIC(10, 2) NOT NULL DEFAULT 0.00,
                    custo_total_peps NUMERIC(10, 2) NOT NULL DEFAULT 0.00,
                    lucro_total NUMERIC(10, 2) NOT NULL DEFAULT 0.00,
                    data_venda TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            cur.execute("""
                ALTER TABLE lote ADD COLUMN IF NOT EXISTS origem TEXT NOT NULL DEFAULT 'legado'
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS ajuste_estoque (
                    id SERIAL PRIMARY KEY,
                    id_produto INTEGER NOT NULL REFERENCES produto(id),
                    id_usuario INTEGER NOT NULL REFERENCES usuario(id),
                    quantidade INTEGER NOT NULL CHECK (quantidade <> 0),
                    justificativa VARCHAR(500) NOT NULL,
                    custo_total NUMERIC NOT NULL,
                    data_ajuste TIMESTAMP NOT NULL
                )
            """)
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS item_venda (
                    id SERIAL PRIMARY KEY,
                    id_venda INTEGER NOT NULL REFERENCES venda(id),
                    id_lote INTEGER NOT NULL REFERENCES lote(id),
                    quantidade INTEGER NOT NULL CHECK (quantidade > 0),
                    preco_unitario NUMERIC(10, 2) NOT NULL DEFAULT 0.00,
                    custo_unitario_lote NUMERIC(10, 2) NOT NULL CHECK (custo_unitario_lote >= 0)
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS auditoria (
                    id SERIAL PRIMARY KEY,
                    id_usuario INTEGER REFERENCES usuario(id),
                    acao VARCHAR(100) NOT NULL,
                    data_hora TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            cur.execute("""
                CREATE TABLE IF NOT EXISTS pedido_reserva (
                    id SERIAL PRIMARY KEY,
                    chave_envio UUID NOT NULL UNIQUE,
                    referencia VARCHAR(100) NOT NULL DEFAULT '',
                    id_usuario INTEGER NOT NULL REFERENCES usuario(id),
                    registrado_em TIMESTAMPTZ NOT NULL DEFAULT statement_timestamp(),
                    expira_em TIMESTAMPTZ NOT NULL DEFAULT (statement_timestamp() + INTERVAL '24 hours'),
                    id_venda INTEGER UNIQUE REFERENCES venda(id),
                    confirmado_em TIMESTAMPTZ,
                    CHECK ((id_venda IS NULL) = (confirmado_em IS NULL))
                )
            """)
            cur.execute("""
                ALTER TABLE auditoria ADD COLUMN IF NOT EXISTS recurso TEXT,
                                      ADD COLUMN IF NOT EXISTS resultado TEXT
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS item_reserva (
                    id_pedido INTEGER NOT NULL REFERENCES pedido_reserva(id),
                    id_produto INTEGER NOT NULL REFERENCES produto(id),
                    quantidade INTEGER NOT NULL CHECK (quantidade > 0),
                    preco_unitario NUMERIC(10, 2) NOT NULL CHECK (preco_unitario >= 0),
                    linha INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (id_pedido, id_produto, linha)
                )
            """)
            cur.execute("ALTER TABLE item_reserva ADD COLUMN IF NOT EXISTS linha INTEGER NOT NULL DEFAULT 1")
            cur.execute("""
                DO $$
                BEGIN
                    IF EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'item_reserva'::regclass
                               AND contype = 'p' AND cardinality(conkey) = 2) THEN
                        ALTER TABLE item_reserva DROP CONSTRAINT item_reserva_pkey,
                            ADD PRIMARY KEY (id_pedido, id_produto, linha);
                    END IF;
                END $$
            """)
            for tabela in ("lote", "item_venda", "ajuste_estoque", "item_reserva"):
                cur.execute(f"""
                    ALTER TABLE {tabela} ADD COLUMN IF NOT EXISTS descricao_produto TEXT,
                                         ADD COLUMN IF NOT EXISTS categoria_produto TEXT
                """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS envio_operacao (
                    chave UUID PRIMARY KEY,
                    id_usuario INTEGER NOT NULL REFERENCES usuario(id),
                    acao TEXT NOT NULL,
                    assinatura TEXT NOT NULL,
                    mensagem TEXT
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS sessao_usuario (
                    chave UUID PRIMARY KEY,
                    id_usuario INTEGER NOT NULL REFERENCES usuario(id),
                    ultima_atividade BIGINT NOT NULL
                )
            """)
            cur.execute("CREATE INDEX IF NOT EXISTS sessao_usuario_atividade_idx ON sessao_usuario (ultima_atividade)")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS limite_login (
                    chave TEXT PRIMARY KEY,
                    falhas INTEGER NOT NULL DEFAULT 0,
                    inicio_janela TIMESTAMPTZ NOT NULL DEFAULT statement_timestamp(),
                    bloqueado_ate TIMESTAMPTZ
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS atualizacao_estoque (
                    id BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (id),
                    versao BIGINT NOT NULL DEFAULT 0
                )
            """)
            cur.execute("INSERT INTO atualizacao_estoque (id) VALUES (TRUE) ON CONFLICT DO NOTHING")
            cur.execute("""
                CREATE OR REPLACE FUNCTION sinalizar_atualizacao_estoque() RETURNS trigger
                LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
                BEGIN
                    UPDATE atualizacao_estoque SET versao = versao + 1 WHERE id;
                    RETURN NULL;
                END $$
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION preservar_auditoria() RETURNS trigger
                LANGUAGE plpgsql AS $$
                BEGIN
                    RAISE EXCEPTION 'Os registros da auditoria são permanentes.'
                        USING ERRCODE = '55000';
                END $$
            """)
            cur.execute("""
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM pg_trigger WHERE tgrelid = 'auditoria'::regclass
                        AND tgname = 'auditoria_atualizacao_estoque'
                    ) THEN
                        CREATE CONSTRAINT TRIGGER auditoria_atualizacao_estoque
                            AFTER INSERT ON auditoria DEFERRABLE INITIALLY DEFERRED
                            FOR EACH ROW EXECUTE FUNCTION sinalizar_atualizacao_estoque();
                    END IF;
                    IF NOT EXISTS (
                        SELECT 1 FROM pg_trigger WHERE tgrelid = 'auditoria'::regclass
                        AND tgname = 'auditoria_somente_inclusao'
                    ) THEN
                        CREATE TRIGGER auditoria_somente_inclusao BEFORE UPDATE OR DELETE OR TRUNCATE
                            ON auditoria FOR EACH STATEMENT EXECUTE FUNCTION preservar_auditoria();
                    END IF;
                END $$
            """)
            cur.execute("""
                CREATE INDEX IF NOT EXISTS produto_descricao_idx ON produto (descricao, id)
            """)
            cur.execute("""
                CREATE INDEX IF NOT EXISTS produto_categoria_idx ON produto (categoria, descricao, id)
            """)
            cur.execute("""
                CREATE INDEX IF NOT EXISTS lote_saldo_ordem_idx
                ON lote (id_produto, (data_entrada::date), id) WHERE quantidade_atual > 0
            """)
            cur.execute("DROP INDEX IF EXISTS lote_saldo_peps_idx")
            cur.execute("""
                CREATE INDEX IF NOT EXISTS item_reserva_produto_idx ON item_reserva (id_produto, id_pedido)
            """)
            cur.execute("""
                CREATE INDEX IF NOT EXISTS pedido_reserva_expiracao_idx
                ON pedido_reserva (expira_em) WHERE id_venda IS NULL
            """)
            cur.execute("CREATE INDEX IF NOT EXISTS lote_data_idx ON lote (data_entrada)")
            cur.execute("CREATE INDEX IF NOT EXISTS venda_data_idx ON venda (data_venda)")
            cur.execute("CREATE INDEX IF NOT EXISTS item_venda_venda_idx ON item_venda (id_venda)")
            cur.execute("CREATE INDEX IF NOT EXISTS ajuste_estoque_data_idx ON ajuste_estoque (data_ajuste)")
            cur.execute("CREATE INDEX IF NOT EXISTS auditoria_data_idx ON auditoria (data_hora DESC, id DESC)")

        conn.commit()


def autenticar_usuario(login, senha):
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT id, nome, login, senha_hash, perfil, versao_sessao, trocar_senha
                   FROM usuario WHERE login = %s AND ativo""",
                (login.strip(),),
            )
            row = cur.fetchone()
            chave = f"usuario:{row[0]}" if row else "desconhecido"
            cur.execute("INSERT INTO limite_login (chave) VALUES (%s) ON CONFLICT DO NOTHING", (chave,))
            cur.execute("""
                SELECT falhas, inicio_janela, bloqueado_ate
                FROM limite_login WHERE chave = %s FOR UPDATE
            """, (chave,))
            falhas, inicio, bloqueado_ate = cur.fetchone()
            cur.execute("SELECT clock_timestamp()")
            agora = cur.fetchone()[0]
            if bloqueado_ate and bloqueado_ate > agora:
                return None, ceil((bloqueado_ate - agora).total_seconds())

            senha_valida = check_password_hash(row[3] if row else HASH_LOGIN_DESCONHECIDO, senha)
            if row and senha_valida:
                if falhas:
                    cur.execute("""
                        UPDATE limite_login SET falhas = 0, inicio_janela = %s, bloqueado_ate = NULL
                        WHERE chave = %s
                    """, (agora, chave))
                registrar_auditoria(conn, row[0], f"Login realizado: {row[2]}", f"usuario:{row[0]}")
                return {
                    "id": row[0], "nome": row[1], "login": row[2],
                    "perfil": row[4], "versao": row[5], "trocar_senha": row[6],
                }, 0

            if not falhas or agora >= inicio + INTERVALO_LOGIN:
                falhas, inicio = 0, agora
            falhas += 1
            bloqueado_ate = agora + INTERVALO_LOGIN if falhas >= MAX_FALHAS_LOGIN else None
            cur.execute("""
                UPDATE limite_login SET falhas = %s, inicio_janela = %s, bloqueado_ate = %s
                WHERE chave = %s
            """, (falhas, inicio, bloqueado_ate, chave))
            acao = "Falha no login: bloqueio temporário" if bloqueado_ate else "Falha no login"
            registrar_auditoria(conn, row[0] if row else None, acao,
                                f"usuario:{row[0]}" if row else "login", "bloqueio" if bloqueado_ate else "falha")
            return None, int(INTERVALO_LOGIN.total_seconds()) if bloqueado_ate else 0


def iniciar_sessao(chave, id_usuario, agora, limite):
    with get_connection() as conn:
        conn.execute("DELETE FROM sessao_usuario WHERE ultima_atividade <= %s", (agora - limite,))
        conn.execute("""
            INSERT INTO sessao_usuario (chave, id_usuario, ultima_atividade)
            VALUES (%s, %s, %s)
        """, (chave, id_usuario, agora))


def renovar_sessao(chave, agora, limite):
    with get_connection() as conn:
        return conn.execute("""
            UPDATE sessao_usuario SET ultima_atividade = GREATEST(ultima_atividade, %s)
            WHERE chave = %s AND ultima_atividade > %s
        """, (agora, chave, agora - limite)).rowcount == 1


def encerrar_sessao(chave, id_usuario):
    with get_connection() as conn:
        if conn.execute("DELETE FROM sessao_usuario WHERE chave = %s AND id_usuario = %s",
                        (chave, id_usuario)).rowcount:
            registrar_auditoria(conn, id_usuario, "Sessão encerrada", "sessao")


def obter_acesso_usuario(id_usuario, chave_sessao, incluir_versao_estoque=False):
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT u.perfil, u.versao_sessao, u.trocar_senha, s.ultima_atividade,
                       CASE WHEN %s THEN (
                           SELECT a.versao::text || ':' || COALESCE((
                               SELECT EXTRACT(EPOCH FROM r.expira_em)::text
                               FROM pedido_reserva r
                               WHERE r.id_venda IS NULL AND r.expira_em <= statement_timestamp()
                               ORDER BY r.expira_em DESC LIMIT 1
                           ), '')
                           FROM atualizacao_estoque a WHERE a.id
                       ) END
                FROM usuario u JOIN sessao_usuario s ON s.id_usuario = u.id
                WHERE u.id = %s AND s.chave = %s AND u.ativo
                """,
                (incluir_versao_estoque, id_usuario, chave_sessao),
            )
            return cur.fetchone()


def criar_usuario(nome, login, senha, perfil, id_responsavel=None):
    if not nome or len(nome) > 100 or not login or len(login) > 50:
        return False, "Informe um nome de até 100 caracteres e um usuário de até 50."
    if not 8 <= len(senha) <= 128:
        return False, "A senha deve ter entre 8 e 128 caracteres."

    with get_connection() as conn:
        with conn.cursor() as cur:
            perfis = ("Proprietário",) if id_responsavel is None else obter_perfis_gerenciaveis(cur, id_responsavel)
            if perfil not in perfis:
                return False, "Você não pode criar uma conta com esse perfil."
            cur.execute(
                """INSERT INTO usuario (nome, login, senha_hash, perfil, trocar_senha)
                   VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING id""",
                (nome, login, generate_password_hash(senha), perfil, id_responsavel is not None),
            )
            criado = cur.fetchone()
            if criado is None:
                return False, "O nome de usuário já existe ou a conta Proprietário já foi criada."
            registrar_auditoria(conn, id_responsavel or criado[0], f"Conta criada: {login} ({perfil})", f"usuario:{criado[0]}")
    return True, "Usuário criado com sucesso."


def obter_perfis_gerenciaveis(cur, id_responsavel):
    cur.execute(
        """SELECT perfil FROM usuario WHERE id = %s AND ativo AND NOT trocar_senha
           FOR SHARE""",
        (id_responsavel,),
    )
    usuario = cur.fetchone()
    return PERFIS_GERENCIAVEIS.get(usuario[0], ()) if usuario else ()


def listar_usuarios_gerenciaveis(id_responsavel):
    with get_connection() as conn:
        with conn.cursor() as cur:
            perfis = obter_perfis_gerenciaveis(cur, id_responsavel)
            cur.execute(
                """SELECT id, nome, login, perfil, ativo FROM usuario
                   WHERE perfil = ANY(%s) ORDER BY nome, login""",
                (list(perfis),),
            )
            return cur.fetchall()


def atualizar_acesso_usuario(id_responsavel, id_usuario, acao, senha=""):
    if acao == "redefinir" and not 8 <= len(senha) <= 128:
        return False, "A senha temporária deve ter entre 8 e 128 caracteres."
    if acao not in ("desativar", "redefinir"):
        return False, "Ação inválida."

    with get_connection() as conn:
        with conn.cursor() as cur:
            perfis = obter_perfis_gerenciaveis(cur, id_responsavel)
            if acao == "desativar":
                cur.execute(
                    """UPDATE usuario SET ativo = FALSE, versao_sessao = versao_sessao + 1
                       WHERE id = %s AND ativo AND perfil = ANY(%s) RETURNING login""",
                    (id_usuario, list(perfis)),
                )
            else:
                cur.execute(
                    """UPDATE usuario SET senha_hash = %s, trocar_senha = TRUE,
                           versao_sessao = versao_sessao + 1
                       WHERE id = %s AND ativo AND perfil = ANY(%s) RETURNING login""",
                    (generate_password_hash(senha), id_usuario, list(perfis)),
                )
            usuario = cur.fetchone()
            if not usuario:
                return False, "Conta indisponível para essa ação."
            registrar_auditoria(conn, id_responsavel, f"{acao.capitalize()} conta: {usuario[0]}", f"usuario:{id_usuario}")
    return True, "Acesso atualizado com sucesso."


def trocar_senha_temporaria(id_usuario, versao, senha):
    if not 8 <= len(senha) <= 128:
        return False, "A nova senha deve ter entre 8 e 128 caracteres."
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT senha_hash FROM usuario WHERE id = %s AND ativo
                   AND trocar_senha AND versao_sessao = %s FOR UPDATE""",
                (id_usuario, versao),
            )
            usuario = cur.fetchone()
            if not usuario:
                return False, "A sessão foi alterada. Entre novamente."
            if check_password_hash(usuario[0], senha):
                return False, "Escolha uma senha diferente da temporária."
            cur.execute(
                """UPDATE usuario SET senha_hash = %s, trocar_senha = FALSE,
                       versao_sessao = versao_sessao + 1 WHERE id = %s""",
                (generate_password_hash(senha), id_usuario),
            )
            registrar_auditoria(conn, id_usuario, "Troca de senha temporária", f"usuario:{id_usuario}")
    return True, "Senha atualizada. Entre com a nova senha."


def listar_estoque(termo="", categoria="", pagina=1, *, somente_ativos=False, ean=None,
                   tamanho=TAMANHO_PAGINA_ESTOQUE):
    filtros = []
    parametros = []
    if somente_ativos:
        filtros.append("status")
    if ean is not None:
        filtros.append("codigo_barras = %s")
        parametros.append(ean)
    if categoria:
        filtros.append("categoria = %s")
        parametros.append(categoria)
    if termo:
        literal = termo.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        busca = f"%{literal}%"
        filtros.append("(codigo_barras ILIKE %s OR descricao ILIKE %s OR categoria ILIKE %s)")
        parametros.extend((busca, busca, busca))

    where = "WHERE " + " AND ".join(filtros) if filtros else ""
    with get_connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(f"""
                WITH pagina AS (
                    SELECT id, codigo_barras, descricao, categoria, preco_venda, estoque_minimo, status
                    FROM produto
                    {where}
                    ORDER BY descricao, id
                    LIMIT %s OFFSET %s
                )
                SELECT p.*, saldo.fisico, reserva.reservado,
                       saldo.fisico - reserva.reservado AS disponivel
                FROM pagina p
                CROSS JOIN LATERAL (
                    SELECT COALESCE(SUM(quantidade_atual), 0) AS fisico
                    FROM lote WHERE id_produto = p.id AND quantidade_atual > 0
                ) saldo
                CROSS JOIN LATERAL (
                    SELECT COALESCE(SUM(i.quantidade), 0) AS reservado
                    FROM item_reserva i JOIN pedido_reserva r ON r.id = i.id_pedido
                    WHERE i.id_produto = p.id AND r.id_venda IS NULL
                      AND r.expira_em > statement_timestamp()
                ) reserva
                ORDER BY p.descricao, p.id
            """, (*parametros, tamanho + 1, (pagina - 1) * tamanho))
            produtos = cur.fetchall()
    return produtos[:tamanho], len(produtos) > tamanho


def consultar_produto(ean, incluir_inativo=False):
    produtos, _ = listar_estoque(somente_ativos=not incluir_inativo, ean=ean)
    return produtos[0] if produtos else None


def listar_categorias():
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT DISTINCT categoria FROM produto ORDER BY categoria")
            return [linha[0] for linha in cur]


def listar_categorias_movimentos():
    with get_connection() as conn:
        return [linha[0] for linha in conn.execute("""
            SELECT categoria FROM produto
            UNION SELECT categoria_produto FROM lote WHERE categoria_produto IS NOT NULL
            UNION SELECT categoria_produto FROM item_venda WHERE categoria_produto IS NOT NULL
            UNION SELECT categoria_produto FROM ajuste_estoque WHERE categoria_produto IS NOT NULL
            ORDER BY 1
        """)]


def reservar_chave_envio(cur, chave, id_usuario, acao, dados):
    if chave is None:
        return None
    assinatura = sha256(repr(dados).encode()).hexdigest()
    cur.execute("""
        INSERT INTO envio_operacao (chave, id_usuario, acao, assinatura) VALUES (%s, %s, %s, %s)
        ON CONFLICT DO NOTHING RETURNING chave
    """, (chave, id_usuario, acao, assinatura))
    if cur.fetchone():
        if acao != "reserva":
            cur.execute("SELECT 1 FROM pedido_reserva WHERE chave_envio = %s", (chave,))
            if cur.fetchone():
                raise OperacaoEstoqueInvalida("Este formulário já foi usado para um pedido. Abra a tela novamente.")
        return None
    cur.execute("""
        SELECT mensagem FROM envio_operacao
        WHERE chave = %s AND id_usuario = %s AND acao = %s AND assinatura = %s
    """, (chave, id_usuario, acao, assinatura))
    envio = cur.fetchone()
    if not envio or not envio[0]:
        raise OperacaoEstoqueInvalida("Este formulário já foi usado para outra operação. Abra a tela novamente.")
    return envio[0]


def salvar_resultado_envio(cur, chave, mensagem):
    if chave is not None:
        cur.execute("UPDATE envio_operacao SET mensagem = %s WHERE chave = %s", (mensagem, chave))
    return True, mensagem


def inteiro_estoque(valor, minimo, rotulo):
    if isinstance(valor, str) and re.fullmatch(r"[0-9]{1,10}", valor.strip()):
        valor = int(valor)
    if type(valor) is not int or not minimo <= valor <= 2_147_483_647:
        raise OperacaoEstoqueInvalida(f"Informe {rotulo} inteira dentro do limite.")
    return valor


def texto_produto(valor, limite, rotulo):
    if not isinstance(valor, str) or not valor.strip() or len(valor.strip()) > limite or "\x00" in valor:
        raise OperacaoEstoqueInvalida(f"Informe {rotulo} com até {limite} caracteres.")
    return valor.strip()


def normalizar_lote(lote):
    if not isinstance(lote, dict):
        raise OperacaoEstoqueInvalida("Item inválido na lista de entrada.")
    return (
        texto_produto(lote.get("ean"), 50, "o código"),
        texto_produto(lote.get("descricao"), 150, "a descrição"),
        texto_produto(lote.get("categoria") or "Geral", 50, "a categoria"),
        inteiro_estoque(lote.get("qtd"), 1, "uma quantidade"),
        inteiro_estoque(lote.get("estoque_minimo", 5), 0, "uma quantidade mínima"),
        normalizar_preco_unitario(lote.get("custo")),
        normalizar_preco_unitario(lote.get("venda")),
        lote.get("reativar") is True,
    )


def registrar_entrada_lotes(lotes, id_usuario, data_recebimento=None, chave_envio=None):
    try:
        if not isinstance(lotes, list) or not lotes:
            raise OperacaoEstoqueInvalida("Adicione pelo menos um lote à entrada.")
        preparados = []
        for numero, lote in enumerate(lotes, 1):
            try:
                preparados.append(normalizar_lote(lote))
            except OperacaoEstoqueInvalida as erro:
                raise OperacaoEstoqueInvalida(f"Lote {numero}: {erro}") from None
        catalogo = {}
        conflitos = set()
        for ean, descricao, categoria, _, minimo, _, venda, reativar in preparados:
            dados = (descricao, categoria, minimo, venda)
            anteriores = catalogo.get(ean)
            if anteriores is None:
                catalogo[ean] = (*dados, reativar)
            else:
                if anteriores[:4] != dados:
                    conflitos.add(ean)
                catalogo[ean] = (*anteriores[:4], anteriores[4] or reativar)

        with get_connection() as conn:
            with conn.cursor() as cur:
                anterior = reservar_chave_envio(cur, chave_envio, id_usuario, "entrada",
                                                (data_recebimento, preparados))
                if anterior:
                    return True, anterior
                produtos = {}
                for ean in sorted(catalogo):
                    descricao, categoria, minimo, venda, reativar = catalogo[ean]
                    cur.execute("""
                        INSERT INTO produto (codigo_barras, descricao, categoria, estoque_minimo, preco_venda)
                        VALUES (%s, %s, %s, %s, %s) ON CONFLICT (codigo_barras) DO NOTHING
                        RETURNING id, descricao, categoria, status
                    """, (ean, descricao, categoria, minimo, venda))
                    produto = cur.fetchone()
                    if produto is not None:
                        if ean in conflitos:
                            raise OperacaoEstoqueInvalida(
                                f"O código novo {ean} aparece com dados diferentes. "
                                "Confira descrição, categoria, preço e estoque mínimo na lista.",
                            )
                    else:
                        cur.execute("""
                            SELECT id, descricao, categoria, status FROM produto
                            WHERE codigo_barras = %s FOR UPDATE
                        """, (ean,))
                        produto = cur.fetchone()
                    if not produto[3]:
                        if not reativar:
                            raise OperacaoEstoqueInvalida(f"O produto {ean} está inativo. Confirme a reativação na entrada.")
                        cur.execute("UPDATE produto SET status = TRUE WHERE id = %s", (produto[0],))
                        registrar_auditoria(conn, id_usuario, "Reativação no recebimento", f"produto:{ean}")
                    produtos[ean] = produto[:3]

                data_entrada = (datetime.combine(data_recebimento, datetime.min.time())
                                if data_recebimento else datetime.now())
                for ean, _, _, qtd, _, custo, _, _ in preparados:
                    id_produto, descricao, categoria = produtos[ean]
                    cur.execute("""
                        INSERT INTO lote (id_produto, quantidade_inicial, quantidade_atual, custo_unitario,
                                          data_entrada, origem, descricao_produto, categoria_produto)
                        VALUES (%s, %s, %s, %s, %s, 'entrada', %s, %s) RETURNING id
                    """, (id_produto, qtd, qtd, custo, data_entrada, descricao, categoria))
                    id_lote = cur.fetchone()[0]
                    registrar_auditoria(conn, id_usuario, f"Entrada lote EAN {ean}: +{qtd} un (custo {custo:.2f})",
                                        f"lote:{id_lote}")
                return salvar_resultado_envio(cur, chave_envio, f"{len(preparados)} lote(s) registrado(s) com sucesso!")
    except OperacaoEstoqueInvalida as erro:
        return False, str(erro)


def registrar_entrada(ean, descricao, qtd, custo_unitario, preco_venda, categoria="Geral",
                      estoque_minimo=5, id_usuario=None, data_recebimento=None, reativar=False):
    return registrar_entrada_lotes([{
        "ean": ean, "descricao": descricao, "qtd": qtd, "categoria": categoria,
        "estoque_minimo": estoque_minimo, "custo": custo_unitario, "venda": preco_venda,
        "reativar": reativar,
    }], id_usuario, data_recebimento)


def atualizar_produto(ean, nova_descricao, novo_preco_venda, nova_categoria="Geral", novo_minimo=5, id_usuario=None):
    if not nova_descricao or len(nova_descricao) > 150 or len(nova_categoria) > 50:
        return False, "Use até 150 caracteres na descrição e até 50 na categoria."
    if not 0 <= novo_minimo <= 2_147_483_647:
        return False, "Informe um estoque mínimo inteiro válido."
    try:
        novo_preco_venda = normalizar_preco_unitario(novo_preco_venda)
    except OperacaoEstoqueInvalida as erro:
        return False, str(erro)

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE produto
                SET descricao = %s,
                    preco_venda = %s,
                    categoria = %s,
                    estoque_minimo = %s
                WHERE codigo_barras = %s AND status
                """,
                (nova_descricao, novo_preco_venda, nova_categoria, novo_minimo, ean),
            )
            if cur.rowcount == 0:
                return False, "Produto não encontrado."
            registrar_auditoria(conn, id_usuario, f"Edição produto EAN {ean}: {nova_descricao}", f"produto:{ean}")
        conn.commit()
    return True, "Produto atualizado com sucesso."


def inativar_produto(ean, id_usuario=None):
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, status FROM produto WHERE codigo_barras = %s FOR UPDATE", (ean,))
            produto = cur.fetchone()
            if produto is None:
                return False, "Produto não encontrado."
            if not produto[1]:
                return True, "O produto já está inativo."
            if quantidade_reservada(cur, produto[0]):
                return False, "O produto tem pedidos em aberto. Aguarde a confirmação ou o vencimento das reservas."
            cur.execute("UPDATE produto SET status = FALSE WHERE id = %s", (produto[0],))
            registrar_auditoria(conn, id_usuario, f"Inativação produto EAN {ean}", f"produto:{ean}")
        conn.commit()
    return True, "Produto inativado no catálogo."


def ajuste_manual_estoque(ean, delta_qtd, justificativa, id_usuario):
    justificativa_limpa = (justificativa or "").strip()
    if not justificativa_limpa:
        return False, "A justificativa é obrigatória para ajuste manual de estoque."
    if len(justificativa_limpa) > 500:
        return False, "Use até 500 caracteres na justificativa."
    if delta_qtd == 0 or not -2_147_483_648 <= delta_qtd <= 2_147_483_647:
        return False, "Informe uma quantidade inteira diferente de zero e dentro do limite."

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, descricao, status, categoria FROM produto WHERE codigo_barras = %s FOR UPDATE", (ean,))
            prod = cur.fetchone()
            if not prod:
                return False, "Produto não encontrado."
            id_produto, descricao, status, categoria = prod
            if not status:
                return False, "Produto inativo. Reative ou dê entrada antes de ajustar."

            agora = datetime.now()
            custo_total = Decimal("0.00")
            if delta_qtd < 0:
                baixa_necessaria = abs(delta_qtd)
                disponivel = saldo_fisico(cur, id_produto) - quantidade_reservada(cur, id_produto)
                if disponivel < baixa_necessaria:
                    return False, f"Saldo disponível ({disponivel} un) insuficiente para remover {baixa_necessaria} un."
                baixas = baixar_lotes_peps(cur, id_produto, baixa_necessaria)
                custo_total = sum(qtd * custo for _, qtd, custo in baixas)
            else:
                cur.execute("""
                    SELECT custo_unitario FROM lote
                    WHERE id_produto = %s AND origem IN ('entrada', 'legado')
                    ORDER BY (origem = 'entrada') DESC, data_entrada::date DESC, id DESC
                    LIMIT 1
                """, (id_produto,))
                entrada_anterior = cur.fetchone()
                if entrada_anterior is None or not entrada_anterior[0].is_finite():
                    return False, "O produto não tem uma entrada com custo válido. Registre uma entrada antes do ajuste."
                custo_unitario = entrada_anterior[0]
                custo_total = delta_qtd * custo_unitario
                cur.execute(
                    """
                    INSERT INTO lote (id_produto, quantidade_inicial, quantidade_atual, custo_unitario, data_entrada, origem)
                    VALUES (%s, %s, %s, %s, %s, 'ajuste')
                    """,
                    (id_produto, delta_qtd, delta_qtd, custo_unitario, agora),
                )

            cur.execute("""
                INSERT INTO ajuste_estoque (id_produto, id_usuario, quantidade, justificativa, custo_total, data_ajuste,
                                            descricao_produto, categoria_produto)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """, (id_produto, id_usuario, delta_qtd, justificativa_limpa, custo_total, agora, descricao, categoria))
            sinal = "+" if delta_qtd > 0 else ""
            registrar_auditoria(
                conn,
                id_usuario,
                f"Ajuste {ean} ({sinal}{delta_qtd}): {justificativa_limpa}",
                f"produto:{ean}",
            )
        conn.commit()
    return True, f"Ajuste registrado ({sinal}{delta_qtd} un) para {descricao}."


def saldo_fisico(cur, id_produto):
    cur.execute(
        """SELECT COALESCE(SUM(quantidade_atual), 0)
           FROM lote WHERE id_produto = %s AND quantidade_atual > 0""",
        (id_produto,),
    )
    return cur.fetchone()[0]


def quantidade_reservada(cur, id_produto, instante=None, excluir_pedido=None):
    cur.execute("""
        SELECT COALESCE(SUM(i.quantidade), 0)
        FROM item_reserva i JOIN pedido_reserva r ON r.id = i.id_pedido
        WHERE i.id_produto = %s AND r.id_venda IS NULL
          AND r.expira_em > COALESCE(%s::timestamptz, statement_timestamp())
          AND r.id IS DISTINCT FROM %s
    """, (id_produto, instante, excluir_pedido))
    return cur.fetchone()[0]


def normalizar_preco_unitario(valor):
    if isinstance(valor, str):
        valor = valor.strip()
        if re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:\.[0-9]{3})+),[0-9]{1,2}", valor):
            valor = valor.replace(".", "").replace(",", ".")
        elif not re.fullmatch(r"[0-9]+(?:\.[0-9]{1,2})?", valor):
            raise OperacaoEstoqueInvalida("Informe um valor válido com até duas casas decimais.")
    try:
        preco = Decimal(str(valor))
        if preco.is_finite() and 0 <= preco <= LIMITE_VALOR_MONETARIO:
            arredondado = preco.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if arredondado == preco:
                return arredondado
    except InvalidOperation:
        pass
    raise OperacaoEstoqueInvalida("Informe um valor unitário válido.")


def consolidar_carrinho(itens):
    if not isinstance(itens, list) or not itens:
        raise OperacaoEstoqueInvalida("O carrinho está vazio.")

    consolidado = {}
    for item in itens:
        if not isinstance(item, dict):
            raise OperacaoEstoqueInvalida("Item inválido no carrinho.")
        ean = texto_produto(item.get("ean"), 50, "o código")
        qtd = inteiro_estoque(item.get("qtd"), 1, "uma quantidade")
        preco_informado = item.get("preco_unitario")
        preco = normalizar_preco_unitario(preco_informado) if preco_informado not in (None, "") else None
        consolidado.setdefault(ean, []).append((qtd, preco))
    return consolidado


def preparar_itens(cur, carrinho, pedido=None):
    # O bloqueio em ordem de EAN serializa vendas, reservas e ajustes do mesmo produto.
    cur.execute("""
        SELECT id, codigo_barras, descricao, preco_venda, status, categoria
        FROM produto WHERE codigo_barras = ANY(%s)
        ORDER BY codigo_barras FOR UPDATE
    """, (list(carrinho),))
    produtos = {linha[1]: linha for linha in cur}
    cur.execute("SELECT clock_timestamp()")
    instante = cur.fetchone()[0]
    id_pedido = None
    if pedido is not None:
        id_pedido, expira_em = pedido
        if instante >= expira_em:
            raise OperacaoEstoqueInvalida("O prazo de 24 horas venceu. Registre um novo pedido.")

    itens = []
    for ean, linhas in carrinho.items():
        if ean not in produtos:
            raise OperacaoEstoqueInvalida(f"Produto com EAN {ean} não encontrado.")
        id_produto, _, descricao, preco_padrao, ativo, categoria = produtos[ean]
        if not ativo:
            raise OperacaoEstoqueInvalida(f"Produto {descricao} (EAN {ean}) está inativo.")

        reservado = quantidade_reservada(cur, id_produto, instante, id_pedido)
        disponivel = saldo_fisico(cur, id_produto) - reservado
        if sum(qtd for qtd, _ in linhas) > disponivel:
            raise OperacaoEstoqueInvalida(f"Saldo disponível insuficiente ({disponivel} un) para {descricao}.")
        for qtd, preco in linhas:
            if preco is None:
                preco = normalizar_preco_unitario(preco_padrao)
            itens.append((id_produto, qtd, preco, descricao, categoria))

    if sum(qtd * preco for _, qtd, preco, _, _ in itens) > LIMITE_VALOR_MONETARIO:
        raise OperacaoEstoqueInvalida("O valor total do carrinho ultrapassa o limite de registro.")
    return itens, instante


def baixar_lotes_peps(cur, id_produto, quantidade):
    cur.execute("""
        SELECT id, quantidade_atual, custo_unitario
        FROM lote WHERE id_produto = %s AND quantidade_atual > 0
        ORDER BY data_entrada::date, id FOR UPDATE
    """, (id_produto,))
    lotes = cur.fetchall()
    baixas = []
    restante = quantidade
    for id_lote, saldo, custo in lotes:
        consumir = min(saldo, restante)
        cur.execute(
            "UPDATE lote SET quantidade_atual = quantidade_atual - %s WHERE id = %s",
            (consumir, id_lote),
        )
        baixas.append((id_lote, consumir, custo))
        restante -= consumir
        if not restante:
            break
    if restante:
        raise OperacaoEstoqueInvalida("O saldo do lote mudou. Consulte o estoque e tente novamente.")
    return baixas


def gravar_venda(conn, cur, itens, id_usuario):
    valor = sum(quantidade * preco for _, quantidade, preco, _, _ in itens)
    custo_total = Decimal("0.00")
    movimentos = []
    for id_produto, quantidade, preco, descricao, categoria in itens:
        for id_lote, consumido, custo in baixar_lotes_peps(cur, id_produto, quantidade):
            movimentos.append((id_lote, consumido, preco, custo, descricao, categoria))
            custo_total += consumido * custo

    lucro = valor - custo_total
    if not custo_total.is_finite() or custo_total > LIMITE_VALOR_MONETARIO:
        raise OperacaoEstoqueInvalida("O custo da venda é inválido ou ultrapassa o limite de registro.")
    cur.execute("""
        INSERT INTO venda (id_usuario, valor_total, custo_total_peps, lucro_total, data_venda)
        VALUES (%s, %s, %s, %s, %s) RETURNING id
    """, (id_usuario, valor, custo_total, lucro, datetime.now()))
    id_venda = cur.fetchone()[0]
    cur.executemany("""
        INSERT INTO item_venda (id_venda, id_lote, quantidade, preco_unitario, custo_unitario_lote,
                                descricao_produto, categoria_produto)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
    """, [(id_venda, *movimento) for movimento in movimentos])
    registrar_auditoria(conn, id_usuario, f"Venda #{id_venda}: total R$ {valor:.2f} (lucro R$ {lucro:.2f})", f"venda:{id_venda}")
    return id_venda, valor, lucro


def registrar_venda_carrinho(itens, id_usuario, chave_envio=None):
    try:
        carrinho = consolidar_carrinho(itens)
        with get_connection() as conn:
            with conn.cursor() as cur:
                anterior = reservar_chave_envio(cur, chave_envio, id_usuario, "venda", carrinho)
                if anterior:
                    return True, anterior
                preparados, _ = preparar_itens(cur, carrinho)
                id_venda, valor, lucro = gravar_venda(conn, cur, preparados, id_usuario)
                return salvar_resultado_envio(
                    cur, chave_envio, f"Venda #{id_venda} concluída! Total: R$ {valor:.2f} | Lucro: R$ {lucro:.2f}.",
                )
    except OperacaoEstoqueInvalida as erro:
        return False, str(erro)


def registrar_pedido(itens, id_usuario, chave_envio, referencia):
    try:
        if len(referencia) > 100:
            raise OperacaoEstoqueInvalida("Use até 100 caracteres na referência do pedido.")
        carrinho = consolidar_carrinho(itens)
        with get_connection() as conn:
            with conn.cursor() as cur:
                anterior = reservar_chave_envio(cur, chave_envio, id_usuario, "reserva", (carrinho, referencia))
                if anterior:
                    return True, anterior
                cur.execute("""
                    INSERT INTO pedido_reserva (chave_envio, referencia, id_usuario)
                    VALUES (%s, %s, %s) ON CONFLICT (chave_envio) DO NOTHING RETURNING id
                """, (chave_envio, referencia, id_usuario))
                novo = cur.fetchone()
                if novo is None:
                    cur.execute(
                        "SELECT id FROM pedido_reserva WHERE chave_envio = %s AND id_usuario = %s",
                        (chave_envio, id_usuario),
                    )
                    pedido = cur.fetchone()
                    if pedido is None:
                        raise OperacaoEstoqueInvalida("Envio inválido. Atualize a página e tente novamente.")
                    return salvar_resultado_envio(cur, chave_envio, f"O pedido #{pedido[0]} já foi registrado.")

                id_pedido = novo[0]
                preparados, instante = preparar_itens(cur, carrinho)
                cur.execute("""
                    UPDATE pedido_reserva
                    SET registrado_em = %s, expira_em = %s::timestamptz + INTERVAL '24 hours'
                    WHERE id = %s
                """, (instante, instante, id_pedido))
                cur.executemany("""
                    INSERT INTO item_reserva (id_pedido, linha, id_produto, quantidade, preco_unitario,
                                              descricao_produto, categoria_produto)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                """, [(id_pedido, linha, *item) for linha, item in enumerate(preparados, 1)])
                registrar_auditoria(conn, id_usuario, f"Pedido #{id_pedido}: reserva de estoque registrada", f"pedido:{id_pedido}")
                return salvar_resultado_envio(
                    cur, chave_envio, f"Pedido #{id_pedido} registrado. O estoque ficará reservado por 24 horas.",
                )
    except OperacaoEstoqueInvalida as erro:
        return False, str(erro)


def confirmar_pagamento(id_pedido, id_usuario):
    if not 0 < id_pedido <= 2147483647:
        return False, "Pedido não encontrado."
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT expira_em, id_venda FROM pedido_reserva WHERE id = %s FOR UPDATE
                """, (id_pedido,))
                pedido = cur.fetchone()
                if pedido is None:
                    return False, "Pedido não encontrado."
                expira_em, venda_existente = pedido
                if venda_existente is not None:
                    return True, f"O pagamento do pedido #{id_pedido} já foi confirmado."

                cur.execute("""
                    SELECT p.codigo_barras, i.quantidade, i.preco_unitario
                    FROM item_reserva i JOIN produto p ON p.id = i.id_produto
                    WHERE i.id_pedido = %s
                    ORDER BY i.linha, i.id_produto
                """, (id_pedido,))
                carrinho = {}
                for ean, qtd, preco in cur:
                    carrinho.setdefault(ean, []).append((qtd, preco))
                preparados, instante = preparar_itens(cur, carrinho, (id_pedido, expira_em))
                id_venda, _, _ = gravar_venda(conn, cur, preparados, id_usuario)
                cur.execute("""
                    UPDATE pedido_reserva SET id_venda = %s, confirmado_em = %s WHERE id = %s
                """, (id_venda, instante, id_pedido))
                registrar_auditoria(conn, id_usuario, f"Pedido #{id_pedido}: pagamento confirmado na venda #{id_venda}", f"pedido:{id_pedido}")
    except OperacaoEstoqueInvalida as erro:
        return False, str(erro)
    return True, f"Pagamento do pedido #{id_pedido} confirmado. Venda #{id_venda} registrada."


def listar_pedidos(pagina):
    with get_connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute("""
                WITH pagina AS (
                    SELECT * FROM pedido_reserva ORDER BY id DESC LIMIT %s OFFSET %s
                )
                SELECT p.*, u.login AS registrado_por, c.login AS confirmado_por, itens.lista, itens.total,
                       CASE WHEN p.id_venda IS NOT NULL THEN 'Confirmado'
                            WHEN p.expira_em <= statement_timestamp() THEN 'Expirado'
                            ELSE 'Aguardando pagamento'
                       END AS situacao
                FROM pagina p
                JOIN usuario u ON u.id = p.id_usuario
                LEFT JOIN venda v ON v.id = p.id_venda
                LEFT JOIN usuario c ON c.id = v.id_usuario
                CROSS JOIN LATERAL (
                    SELECT SUM(i.quantidade * i.preco_unitario) AS total,
                           ARRAY_AGG(i.quantidade || ' × ' || COALESCE(i.descricao_produto, pr.descricao)
                                     || ' (' || pr.codigo_barras || ') · R$ ' || i.preco_unitario
                                     ORDER BY i.linha, i.id_produto) AS lista
                    FROM item_reserva i JOIN produto pr ON pr.id = i.id_produto
                    WHERE i.id_pedido = p.id
                ) itens
                ORDER BY p.id DESC
            """, (TAMANHO_PAGINA_ESTOQUE + 1, (pagina - 1) * TAMANHO_PAGINA_ESTOQUE))
            pedidos = cur.fetchall()
    return pedidos[:TAMANHO_PAGINA_ESTOQUE], len(pedidos) > TAMANHO_PAGINA_ESTOQUE


def obter_resumo_gerencial(pagina=1, inicio=None, fim=None):
    with get_connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute("""
                WITH fisico AS (
                    SELECT id_produto, SUM(quantidade_atual) AS saldo
                    FROM lote WHERE quantidade_atual > 0 GROUP BY id_produto
                ), reservas AS (
                    SELECT i.id_produto, SUM(i.quantidade) AS qtd
                    FROM item_reserva i JOIN pedido_reserva r ON r.id = i.id_pedido
                    WHERE r.id_venda IS NULL AND r.expira_em > statement_timestamp()
                    GROUP BY i.id_produto
                ), saldos AS (
                    SELECT p.id, p.codigo_barras, p.descricao, p.estoque_minimo,
                           COALESCE(f.saldo, 0) - COALESCE(r.qtd, 0) AS disponivel
                    FROM produto p LEFT JOIN fisico f ON f.id_produto = p.id
                    LEFT JOIN reservas r ON r.id_produto = p.id
                    WHERE p.status
                )
                SELECT COUNT(*) AS total,
                       (SELECT COUNT(*) FROM produto) AS total_cadastrados,
                       COUNT(*) FILTER (WHERE disponivel <= 0) AS zerados,
                       COUNT(*) FILTER (WHERE disponivel > 0 AND disponivel <= estoque_minimo) AS criticos,
                       (SELECT COALESCE(jsonb_agg(a ORDER BY a.disponivel, a.descricao, a.id), '[]'::jsonb)
                        FROM (
                            SELECT * FROM saldos WHERE disponivel <= estoque_minimo
                            ORDER BY disponivel, descricao, id LIMIT %s OFFSET %s
                        ) a) AS alertas
                FROM saldos
            """, (TAMANHO_PAGINA_ESTOQUE, (pagina - 1) * TAMANHO_PAGINA_ESTOQUE))
            metricas = cur.fetchone()
            cur.execute("""
                SELECT COALESCE(SUM(quantidade_atual * custo_unitario), 0) AS estoque
                FROM lote WHERE quantidade_atual > 0
            """)
            metricas.update(cur.fetchone())
            cur.execute("""
                SELECT COALESCE(SUM(valor_total), 0) AS vendido,
                       COALESCE(SUM(custo_total_peps), 0) AS custo_vendas,
                       COALESCE(SUM(lucro_total), 0) AS lucro,
                       COALESCE(AVG(valor_total), 0) AS ticket_medio
                FROM venda
                WHERE (%s::date IS NULL OR data_venda >= %s::date)
                  AND (%s::date IS NULL OR data_venda < %s::date + 1)
            """, (inicio, inicio, fim, fim))
            metricas.update(cur.fetchone())
            return metricas


def indicadores_periodo(inicio, fim, hoje):
    with get_connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute("""
                WITH periodo AS (
                    SELECT %s::date AS inicio, %s::date + 1 AS fim, %s::date AS hoje
                ), movimentos AS (
                    SELECT l.data_entrada AS data, l.quantidade_inicial AS quantidade, 'entrada' AS tipo
                    FROM lote l, periodo p
                    WHERE l.origem <> 'ajuste' AND l.data_entrada >= LEAST(p.inicio, p.hoje)
                    UNION ALL
                    SELECT v.data_venda, -i.quantidade, 'venda'
                    FROM venda v JOIN item_venda i ON i.id_venda = v.id, periodo p
                    WHERE v.data_venda >= LEAST(p.inicio, p.hoje)
                    UNION ALL
                    SELECT a.data_ajuste, a.quantidade, 'ajuste'
                    FROM ajuste_estoque a, periodo p
                    WHERE a.data_ajuste >= LEAST(p.inicio, p.hoje)
                ), saldo_atual AS (
                    SELECT COALESCE(SUM(quantidade_atual), 0) AS qtd FROM lote WHERE quantidade_atual > 0
                )
                SELECT COALESCE(SUM(m.quantidade) FILTER (
                           WHERE m.tipo = 'entrada' AND m.data >= p.hoje AND m.data < p.hoje + 1), 0) AS entradas_hoje,
                       COALESCE(SUM(-m.quantidade) FILTER (
                           WHERE m.tipo = 'venda' AND m.data >= p.hoje AND m.data < p.hoje + 1), 0) AS saidas_hoje,
                       COUNT(*) FILTER (WHERE m.tipo = 'ajuste' AND m.data >= p.hoje AND m.data < p.hoje + 1) AS ajustes_hoje,
                       COALESCE(SUM(m.quantidade) FILTER (
                           WHERE m.tipo = 'entrada' AND m.data >= p.inicio AND m.data < p.fim), 0) AS entradas,
                       COALESCE(SUM(-m.quantidade) FILTER (
                           WHERE m.tipo = 'venda' AND m.data >= p.inicio AND m.data < p.fim), 0) AS saidas,
                       COUNT(*) FILTER (WHERE m.tipo = 'ajuste' AND m.data >= p.inicio AND m.data < p.fim) AS ajustes,
                       (SELECT qtd FROM saldo_atual) - COALESCE(SUM(m.quantidade) FILTER (
                           WHERE m.data >= p.inicio), 0) AS saldo_inicial,
                       (SELECT qtd FROM saldo_atual) - COALESCE(SUM(m.quantidade) FILTER (
                           WHERE m.data >= p.fim), 0) AS saldo_final
                FROM movimentos m CROSS JOIN periodo p
            """, (inicio, fim, hoje))
            indicadores = cur.fetchone()
            saldo_medio = Decimal(indicadores["saldo_inicial"] + indicadores["saldo_final"]) / 2
            indicadores["giro"] = (
                Decimal(indicadores["saidas"]) / saldo_medio
                if saldo_medio > 0 and indicadores["saldo_inicial"] >= 0 and indicadores["saldo_final"] >= 0
                else None
            )
            cur.execute("""
                WITH vendas_periodo AS (
                    SELECT l.id_produto, SUM(i.quantidade) AS unidades,
                           SUM(i.quantidade * i.preco_unitario) AS receita,
                           SUM(i.quantidade * (i.preco_unitario - i.custo_unitario_lote)) AS lucro
                    FROM venda v JOIN item_venda i ON i.id_venda = v.id JOIN lote l ON l.id = i.id_lote
                    WHERE v.data_venda >= %s AND v.data_venda < %s::date + 1
                    GROUP BY l.id_produto
                ), produtos AS (
                    SELECT p.id, p.codigo_barras, p.descricao, p.status,
                           COALESCE(v.unidades, 0) AS unidades, v.lucro,
                           100 * v.lucro / NULLIF(v.receita, 0) AS margem
                    FROM produto p LEFT JOIN vendas_periodo v ON v.id_produto = p.id
                    WHERE p.status OR v.unidades IS NOT NULL
                )
                SELECT COALESCE((SELECT jsonb_agg(m ORDER BY m.unidades DESC, m.id)
                                 FROM (SELECT * FROM produtos WHERE unidades > 0 ORDER BY unidades DESC, id LIMIT 5) m), '[]') AS mais_vendidos,
                       COALESCE((SELECT jsonb_agg(m ORDER BY m.unidades, m.id)
                                 FROM (SELECT * FROM produtos WHERE status ORDER BY unidades, id LIMIT 5) m), '[]') AS menor_saida,
                       COALESCE((SELECT jsonb_agg(m ORDER BY m.margem DESC, m.lucro DESC, m.id)
                                 FROM (SELECT * FROM produtos WHERE margem IS NOT NULL
                                       ORDER BY margem DESC, lucro DESC, id LIMIT 5) m), '[]') AS mais_rentaveis
            """, (inicio, fim))
            indicadores.update(cur.fetchone())
            return indicadores


def movimentos_estoque(inicio=None, fim=None, termo="", categoria="", pagina=None):
    filtros = []
    valores = []
    if inicio:
        filtros.append("m.data >= %s")
        valores.append(inicio)
    if fim:
        filtros.append("m.data < %s::date + INTERVAL '1 day'")
        valores.append(fim)
    if termo:
        literal = termo.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        busca = f"%{literal}%"
        filtros.append("(p.codigo_barras ILIKE %s OR COALESCE(m.descricao_produto, p.descricao) ILIKE %s)")
        valores.extend((busca, busca))
    if categoria:
        filtros.append("COALESCE(m.categoria_produto, p.categoria) = %s")
        valores.append(categoria)
    where = "WHERE " + " AND ".join(filtros) if filtros else ""
    paginacao = ""
    if pagina is not None:
        paginacao = "LIMIT %s OFFSET %s"
        valores.extend((TAMANHO_PAGINA_ESTOQUE + 1, (pagina - 1) * TAMANHO_PAGINA_ESTOQUE))

    with get_connection() as conn:
        with conn.cursor(name="relatorio_estoque", row_factory=dict_row) as cur:
            cur.execute(f"""
                WITH movimentos AS (
                    SELECT l.data_entrada AS data, l.id_produto, l.id,
                           CASE WHEN l.origem = 'legado' THEN 'Lote legado' ELSE 'Entrada' END AS tipo,
                           'Lote #' || l.id AS referencia, l.quantidade_inicial AS qtd,
                           l.quantidade_inicial * l.custo_unitario AS custo,
                           NULL::numeric AS receita, NULL::numeric AS lucro, '' AS detalhe,
                           l.descricao_produto, l.categoria_produto
                    FROM lote l WHERE l.origem <> 'ajuste'

                    UNION ALL

                    SELECT v.data_venda, l.id_produto, i.id, 'Saída',
                           'Venda #' || v.id || ' / Lote #' || l.id, -i.quantidade,
                           i.quantidade * i.custo_unitario_lote, i.quantidade * i.preco_unitario,
                           i.quantidade * (i.preco_unitario - i.custo_unitario_lote), '',
                           i.descricao_produto, i.categoria_produto
                    FROM item_venda i JOIN venda v ON v.id = i.id_venda JOIN lote l ON l.id = i.id_lote

                    UNION ALL

                    SELECT a.data_ajuste, a.id_produto, a.id, 'Ajuste', 'Ajuste #' || a.id,
                           a.quantidade, a.custo_total, NULL::numeric, NULL::numeric, a.justificativa,
                           a.descricao_produto, a.categoria_produto
                    FROM ajuste_estoque a
                )
                SELECT m.*, p.codigo_barras, COALESCE(m.descricao_produto, p.descricao) AS descricao,
                       COALESCE(m.categoria_produto, p.categoria) AS categoria
                FROM movimentos m JOIN produto p ON p.id = m.id_produto
                {where}
                ORDER BY m.data DESC, m.tipo, m.id DESC
                {paginacao}
            """, valores)
            yield from cur


def listar_auditoria(limite=50, deslocamento=0, inicio=None, fim=None):
    filtros = []
    parametros = []
    if inicio:
        filtros.append("a.data_hora >= %s")
        parametros.append(inicio)
    if fim:
        filtros.append("a.data_hora < %s::date + INTERVAL '1 day'")
        parametros.append(fim)
    where = "WHERE " + " AND ".join(filtros) if filtros else ""
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT a.id, COALESCE(u.login, 'sistema'), a.acao, a.data_hora, a.recurso, a.resultado
                FROM auditoria a
                LEFT JOIN usuario u ON u.id = a.id_usuario
                {where}
                ORDER BY a.data_hora DESC, a.id DESC
                LIMIT %s OFFSET %s
                """,
                (*parametros, limite, deslocamento),
            )
            return cur.fetchall()
