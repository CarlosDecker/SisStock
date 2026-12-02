import csv
import io
import json
import os
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from secrets import compare_digest, token_urlsafe
from functools import wraps
from tempfile import SpooledTemporaryFile
from time import time
from time import perf_counter
from uuid import UUID, uuid4
import click
import psycopg
from flask import Flask, abort, flash, g, redirect, render_template, request, send_file, session, url_for
from dotenv import load_dotenv
import banco

load_dotenv()

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY") or token_urlsafe(32)
app.config.update(
    TRUSTED_HOSTS=["127.0.0.1", "localhost", "[::1]"],
    SESSION_COOKIE_SAMESITE="Lax",
    INATIVIDADE_SESSAO_SEGUNDOS=30 * 60,
)
PAGINAS_ESTOQUE = {"dashboard", "estoque", "pedidos", "venda", "editar"}

banco.inicializar_banco()


@app.before_request
def verificar_sessao():
    g.inicio_requisicao = perf_counter()
    endpoint = request.endpoint
    pagina_estoque = request.method == "GET" and endpoint in PAGINAS_ESTOQUE
    g.atualizacao_automatica = pagina_estoque and request.headers.get("X-Atualizar-Estoque") == "1"
    leitura_automatica = (g.atualizacao_automatica or endpoint in ("estado_sessao", "atividade_sessao")
                          or (endpoint == "api_produto" and request.headers.get("X-Atualizar-Estoque") == "1"))
    if "usuario_id" not in session or request.endpoint == "static":
        if leitura_automatica:
            abort(401)
        return
    agora = int(time())
    consulta_estado = request.args.get("estoque") if endpoint == "estado_sessao" else None
    consultar_versao = pagina_estoque or consulta_estado in ("1", "painel")
    chave = session.get("chave_sessao")
    acesso = banco.obter_acesso_usuario(session["usuario_id"], chave, consultar_versao) if chave else None
    if not acesso or acesso[1] != session.get("usuario_versao"):
        session.clear()
        if leitura_automatica:
            abort(401)
        return
    perfil, _, senha_temporaria, ultima_atividade, g.versao_estoque = acesso
    if endpoint == "dashboard" or consulta_estado == "painel":
        g.dia_painel = date.today()
        if g.versao_estoque:
            g.versao_estoque = f"{g.versao_estoque}:{g.dia_painel.isoformat()}"
    if agora - ultima_atividade >= app.config["INATIVIDADE_SESSAO_SEGUNDOS"]:
        session.clear()
        flash("Sessão expirada por inatividade. Entre novamente.", "erro")
        if leitura_automatica:
            abort(401)
        return redirect(url_for("login"))
    if session.get("usuario_perfil") != perfil:
        session["usuario_perfil"] = perfil
    if session.get("senha_temporaria") != senha_temporaria:
        session["senha_temporaria"] = senha_temporaria
    if senha_temporaria and endpoint not in ("trocar_senha", "logout", "estado_sessao", "atividade_sessao"):
        return redirect(url_for("trocar_senha"))
    if not leitura_automatica and agora > ultima_atividade and endpoint != "logout":
        g.momento_atividade = agora


@app.after_request
def finalizar_requisicao(resposta):
    momento = g.get("momento_atividade")
    if momento is not None and resposta.status_code < 400 and "chave_sessao" in session:
        try:
            banco.renovar_sessao(session["chave_sessao"], momento, app.config["INATIVIDADE_SESSAO_SEGUNDOS"])
        except psycopg.Error:
            app.logger.exception("Falha ao renovar a sessão")
    if request.endpoint not in (None, "static"):
        resposta.headers["Cache-Control"] = "no-store"
    nonce = g.get("nonce_csp", "")
    scripts = f"'self' 'nonce-{nonce}'" if nonce else "'self'"
    resposta.headers["Content-Security-Policy"] = (
        f"default-src 'self'; script-src {scripts}; style-src 'self' 'unsafe-inline'; "
        "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    )
    resposta.headers["X-Content-Type-Options"] = "nosniff"
    resposta.headers["X-Frame-Options"] = "DENY"
    resposta.headers["Referrer-Policy"] = "no-referrer"
    inicio = g.get("inicio_requisicao")
    if inicio is not None:
        duracao_ms = round((perf_counter() - inicio) * 1000)
        if resposta.status_code >= 500 or duracao_ms >= 2000:
            app.logger.warning("HTTP %s %s status=%s duracao_ms=%s",
                               request.method, request.endpoint or "desconhecido", resposta.status_code, duracao_ms)
    return resposta


@app.get("/api/sessao/estado")
def estado_sessao():
    return {"versao_estoque": g.versao_estoque}


@app.post("/api/sessao/atividade")
def atividade_sessao():
    validar_csrf()
    if not banco.renovar_sessao(session["chave_sessao"], int(time()), app.config["INATIVIDADE_SESSAO_SEGUNDOS"]):
        abort(401)
    return "", 204


@app.context_processor
def disponibilizar_csrf():
    def csrf_token():
        if "csrf_token" not in session:
            session["csrf_token"] = token_urlsafe(32)
        return session["csrf_token"]
    g.nonce_csp = token_urlsafe(24)
    return {"csrf_token": csrf_token, "nonce_csp": g.nonce_csp}


@app.get("/saude")
def saude():
    try:
        with banco.get_connection() as conn:
            conn.execute("SELECT 1")
    except (psycopg.Error, RuntimeError):
        return {"estado": "indisponivel"}, 503
    return {"estado": "ok"}


def validar_csrf():
    esperado = session.get("csrf_token")
    recebido = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token", "")
    if not esperado or not compare_digest(esperado.encode(), recebido.encode()):
        abort(400)


def login_obrigatorio(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if "usuario_id" not in session:
            flash("Faça login para acessar o SisStock.", "erro")
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return decorated


def admin_obrigatorio(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if "usuario_id" not in session:
            flash("Faça login para acessar o SisStock.", "erro")
            return redirect(url_for("login"))
        if session.get("usuario_perfil") not in banco.PERFIS_GERENCIAVEIS:
            banco.registrar_evento(session["usuario_id"], "Acesso negado", request.endpoint, "negado")
            flash("Acesso negado: funcionalidade exclusiva do Administrador.", "erro")
            return redirect(url_for("estoque"))
        return f(*args, **kwargs)
    return decorated


@app.route("/login", methods=["GET", "POST"])
def login():
    if "usuario_id" in session:
        if session.get("usuario_perfil") in banco.PERFIS_GERENCIAVEIS:
            return redirect(url_for("dashboard"))
        return redirect(url_for("venda"))

    if request.method == "POST":
        validar_csrf()
        usuario_login = request.form.get("login", "").strip()
        senha = request.form.get("senha", "")

        user, espera = banco.autenticar_usuario(usuario_login, senha)
        if espera:
            minutos = (espera + 59) // 60
            flash(f"Muitas tentativas de login. Tente novamente em {minutos} min.", "erro")
            return render_template("login.html"), 429, {"Retry-After": str(espera)}
        if user:
            chave = uuid4()
            banco.iniciar_sessao(chave, user["id"], int(time()), app.config["INATIVIDADE_SESSAO_SEGUNDOS"])
            session.clear()
            session["usuario_id"] = user["id"]
            session["usuario_nome"] = user["nome"]
            session["usuario_login"] = user["login"]
            session["usuario_perfil"] = user["perfil"]
            session["usuario_versao"] = user["versao"]
            session["senha_temporaria"] = user["trocar_senha"]
            session["chave_sessao"] = str(chave)
            if user["trocar_senha"]:
                return redirect(url_for("trocar_senha"))
            flash(f"Bem-vindo, {user['nome']} ({user['perfil']}).", "sucesso")
            if user["perfil"] in banco.PERFIS_GERENCIAVEIS:
                return redirect(url_for("dashboard"))
            return redirect(url_for("venda"))

        flash("Login ou senha inválidos.", "erro")

    return render_template("login.html")


@app.cli.command("criar-proprietario")
@click.option("--nome", prompt="Nome")
@click.option("--usuario", prompt="Usuário")
def criar_proprietario(nome, usuario):
    senha = click.prompt("Senha", hide_input=True, confirmation_prompt=True)
    sucesso, msg = banco.criar_usuario(nome.strip(), usuario.strip(), senha, "Proprietário")
    if not sucesso:
        raise click.ClickException(msg)
    click.echo(msg)


@app.route("/usuarios", methods=["GET", "POST"])
@admin_obrigatorio
def usuarios():
    id_responsavel = session["usuario_id"]
    if request.method == "POST":
        validar_csrf()
        sucesso, msg = banco.criar_usuario(
            request.form.get("nome", "").strip(),
            request.form.get("login", "").strip(),
            request.form.get("senha", ""),
            request.form.get("perfil", ""),
            id_responsavel,
        )
        flash(msg, "sucesso" if sucesso else "erro")
        return redirect(url_for("usuarios"))
    return render_template(
        "usuarios.html",
        perfis=banco.PERFIS_GERENCIAVEIS[session["usuario_perfil"]],
        contas=banco.listar_usuarios_gerenciaveis(id_responsavel),
    )


@app.post("/usuarios/<int:id_usuario>/acesso")
@admin_obrigatorio
def gerenciar_acesso(id_usuario):
    validar_csrf()
    sucesso, msg = banco.atualizar_acesso_usuario(
        session["usuario_id"], id_usuario,
        request.form.get("acao", ""), request.form.get("senha", ""),
    )
    flash(msg, "sucesso" if sucesso else "erro")
    return redirect(url_for("usuarios"))


@app.route("/trocar-senha", methods=["GET", "POST"])
@login_obrigatorio
def trocar_senha():
    if not session.get("senha_temporaria"):
        return redirect(url_for("login"))
    if request.method == "POST":
        validar_csrf()
        senha = request.form.get("senha", "")
        if senha != request.form.get("confirmacao", ""):
            flash("As senhas devem ser iguais.", "erro")
            return redirect(url_for("trocar_senha"))
        sucesso, msg = banco.trocar_senha_temporaria(
            session["usuario_id"], session["usuario_versao"], senha,
        )
        if sucesso:
            banco.encerrar_sessao(session["chave_sessao"], session["usuario_id"])
            session.clear()
        flash(msg, "sucesso" if sucesso else "erro")
        return redirect(url_for("login" if sucesso else "trocar_senha"))
    return render_template("trocar_senha.html")


@app.post("/logout")
@login_obrigatorio
def logout():
    validar_csrf()
    banco.encerrar_sessao(session["chave_sessao"], session["usuario_id"])
    session.clear()
    flash("Sessão encerrada.", "sucesso")
    return redirect(url_for("login"))


def codigo_produto(ean):
    codigo = (ean if ean is not None else request.args.get("codigo", "")).strip()
    return codigo if len(codigo) <= 50 and "\x00" not in codigo else ""


@app.get("/api/produto/<path:ean>")
@app.get("/api/produto")
@login_obrigatorio
def api_produto(ean=None):
    p = banco.consultar_produto(codigo_produto(ean), incluir_inativo=consulta_inclui_inativos())
    if not p:
        return {"encontrado": False}
    return {
        "encontrado": True,
        "ean": p["codigo_barras"],
        "descricao": p["descricao"],
        "saldo": p["disponivel"],
        "saldo_fisico": p["fisico"],
        "preco_venda": float(p["preco_venda"]),
        "categoria": p["categoria"],
        "estoque_minimo": p["estoque_minimo"],
        "ativo": p["status"],
    }, {"Cache-Control": "no-store"}


@app.get("/api/produtos/busca")
@login_obrigatorio
def buscar_produtos_venda():
    termo = request.args.get("q", "").strip()[:150]
    if len(termo) < 2:
        return {"produtos": []}
    produtos, _ = banco.listar_estoque(termo, somente_ativos=not consulta_inclui_inativos(), tamanho=12)
    return {"produtos": [
        {"ean": p["codigo_barras"], "descricao": p["descricao"], "saldo": p["disponivel"],
         "preco_venda": float(p["preco_venda"]), "ativo": p["status"]} for p in produtos
    ]}


def consulta_inclui_inativos():
    return request.args.get("inativos") == "1" and session.get("usuario_perfil") in banco.PERFIS_GERENCIAVEIS


@app.route("/")
@admin_obrigatorio
def dashboard():
    hoje = g.dia_painel
    try:
        inicio, fim = periodo_solicitado(request.args)
        fim = fim or hoje
        inicio = inicio or fim - timedelta(days=29)
        if inicio > fim or fim > hoje:
            raise ValueError("Selecione um período válido até hoje.")
    except (ValueError, OverflowError) as erro:
        flash(str(erro), "erro")
        return redirect(url_for("dashboard"))
    pagina = pagina_solicitada()
    metricas = banco.obter_resumo_gerencial(pagina, inicio, fim)
    logs = banco.listar_auditoria(15)
    tem_proxima = metricas["zerados"] + metricas["criticos"] > pagina * banco.TAMANHO_PAGINA_ESTOQUE
    return render_template(
        "dashboard.html", metricas=metricas, logs=logs, pagina=pagina, tem_proxima=tem_proxima,
        indicadores=banco.indicadores_periodo(inicio, fim, hoje), inicio=inicio, fim=fim, hoje=hoje,
    )


def filtros_relatorio(campos):
    inicio, fim = periodo_solicitado(campos)
    return {
        "inicio": inicio, "fim": fim, "termo": campos.get("q", "").strip()[:150],
        "categoria": campos.get("categoria", "").strip()[:50],
    }


def periodo_solicitado(campos):
    inicio = campos.get("inicio", "")
    fim = campos.get("fim", "")
    try:
        inicio = date.fromisoformat(inicio) if inicio else None
        fim = date.fromisoformat(fim) if fim else None
    except ValueError:
        raise ValueError("Informe datas válidas para filtrar o relatório.") from None
    if inicio and fim and inicio > fim:
        raise ValueError("A data inicial deve ser anterior ou igual à data final.")
    return inicio, fim


@app.get("/auditoria")
@admin_obrigatorio
def auditoria():
    try:
        inicio, fim = periodo_solicitado(request.args)
    except ValueError as erro:
        flash(str(erro), "erro")
        return redirect(url_for("auditoria"))
    pagina = pagina_solicitada()
    limite = banco.TAMANHO_PAGINA_ESTOQUE
    eventos = banco.listar_auditoria(limite + 1, (pagina - 1) * limite, inicio, fim)
    return render_template(
        "auditoria.html", logs=eventos[:limite], inicio=inicio, fim=fim, pagina=pagina,
        tem_proxima=len(eventos) > limite,
    )


@app.route("/relatorios", methods=["GET", "POST"])
@admin_obrigatorio
def relatorios():
    if request.method == "POST":
        validar_csrf()
    try:
        filtros = filtros_relatorio(request.form if request.method == "POST" else request.args)
    except ValueError as erro:
        flash(str(erro), "erro")
        return redirect(url_for("relatorios"))

    if request.method == "POST":
        arquivo = SpooledTemporaryFile(max_size=1024 * 1024)
        try:
            for parte in csv_movimentos(filtros):
                arquivo.write(parte.encode("utf-8"))
            arquivo.seek(0)
            banco.registrar_evento(session["usuario_id"], "Arquivo CSV gerado", "relatorio:movimentos")
            return send_file(arquivo, mimetype="text/csv", as_attachment=True,
                             download_name="SisStock-movimentacoes.csv", conditional=False)
        except (psycopg.Error, OSError, ValueError, RuntimeError):
            arquivo.close()
            app.logger.exception("Falha ao gerar CSV")
            try:
                banco.registrar_evento(session["usuario_id"], "Falha ao gerar CSV", "relatorio:movimentos", "falha")
            except psycopg.Error:
                app.logger.exception("Falha ao registrar auditoria do CSV")
            flash("Não foi possível gerar o CSV. Tente novamente.", "erro")
            return redirect(url_for("relatorios", inicio=filtros["inicio"], fim=filtros["fim"],
                                    q=filtros["termo"], categoria=filtros["categoria"]))

    pagina = pagina_solicitada()
    movimentos = list(banco.movimentos_estoque(**filtros, pagina=pagina))
    limite = banco.TAMANHO_PAGINA_ESTOQUE
    return render_template(
        "relatorios.html", filtros=filtros, movimentos=movimentos[:limite],
        categorias=banco.listar_categorias_movimentos(), pagina=pagina, tem_proxima=len(movimentos) > limite,
    )


def csv_movimentos(filtros):
    def texto_csv(valor):
        if valor.lstrip().startswith(("=", "+", "-", "@")) or valor.startswith(("\t", "\r", "\n")):
            return "'" + valor
        return valor

    def valor_csv(valor):
        return "" if valor is None else f"{valor:.2f}".replace(".", ",")

    buffer = io.StringIO()
    escritor = csv.writer(buffer, delimiter=";")
    escritor.writerow(["Data", "Movimento", "Referência", "Código", "Descrição", "Categoria",
                       "Quantidade", "Custo (R$)", "Receita (R$)", "Lucro (R$)", "Detalhe"])
    yield "\ufeff" + buffer.getvalue()
    for m in banco.movimentos_estoque(**filtros):
        buffer.seek(0)
        buffer.truncate()
        escritor.writerow([
            m["data"].strftime("%d/%m/%Y %H:%M:%S"), m["tipo"], m["referencia"],
            texto_csv(m["codigo_barras"]), texto_csv(m["descricao"]), texto_csv(m["categoria"]),
            m["qtd"], valor_csv(m["custo"]), valor_csv(m["receita"]), valor_csv(m["lucro"]),
            texto_csv(m["detalhe"]),
        ])
        yield buffer.getvalue()


@app.route("/estoque")
@login_obrigatorio
def estoque():
    termo = request.args.get("q", "").strip()[:150]
    categoria = request.args.get("categoria", "").strip()[:50]
    pagina = pagina_solicitada()
    produtos, tem_proxima = banco.listar_estoque(termo, categoria, pagina)
    return render_template(
        "estoque.html", produtos=produtos, termo=termo, categoria=categoria,
        categorias=banco.listar_categorias(), pagina=pagina, tem_proxima=tem_proxima,
    )


def pagina_solicitada():
    return min(max(request.args.get("pagina", 1, type=int), 1), 2_147_483_647)


def resposta_registro(sucesso, mensagem, destino, status_erro=422):
    url = url_for(destino)
    if request.accept_mimetypes.best == "application/json":
        if not sucesso:
            return {"mensagem": mensagem}, status_erro
        flash(mensagem, "sucesso")
        return {"destino": url}
    flash(mensagem, "sucesso" if sucesso else "erro")
    return redirect(url)


@app.route("/entrada", methods=["GET", "POST"])
@admin_obrigatorio
def entrada():
    if request.method == "GET":
        return render_template("entrada.html", chave_envio=uuid4())
    validar_csrf()
    try:
        chave = UUID(request.form.get("chave_envio", ""))
        data_recebimento = request.form.get("data_recebimento", "")
        data_lote = date.fromisoformat(data_recebimento) if data_recebimento else None
        if data_lote and data_lote > date.today():
            return resposta_registro(False, "Informe uma data de recebimento válida, até hoje.", "entrada")

        lotes_json = request.form.get("lotes_json", "").strip()
        lotes = json.loads(lotes_json, parse_float=Decimal) if lotes_json else [{
            "ean": request.form.get("ean"), "descricao": request.form.get("descricao"),
            "categoria": request.form.get("categoria"), "qtd": request.form.get("qtd"),
            "estoque_minimo": request.form.get("estoque_minimo", "5"),
            "custo": request.form.get("compra"), "venda": request.form.get("venda"),
            "reativar": request.form.get("reativar") == "sim",
        }]
    except (ValueError, InvalidOperation):
        return resposta_registro(False, "Confira a data de recebimento e os dados da entrada.", "entrada")
    try:
        sucesso, msg = banco.registrar_entrada_lotes(lotes, session["usuario_id"], data_lote, chave)
    except psycopg.Error:
        app.logger.exception("Falha ao registrar a entrada")
        return resposta_registro(False, "Não foi possível confirmar a entrada. Tente novamente.", "entrada", 503)
    return resposta_registro(sucesso, msg, "entrada")


@app.route("/editar/<path:ean>", methods=["GET", "POST"])
@app.route("/editar", methods=["GET", "POST"])
@admin_obrigatorio
def editar(ean=None):
    ean = codigo_produto(ean)
    if request.method == "POST":
        validar_csrf()
        nova_descricao = request.form.get("descricao", "").strip()
        nova_categoria = request.form.get("categoria", "Geral").strip() or "Geral"
        preco_str = request.form.get("preco_venda", "0").strip()
        minimo_str = request.form.get("estoque_minimo", "5").strip()

        if not nova_descricao:
            flash("A descrição não pode ficar vazia.", "erro")
            return redirect(url_for("editar", codigo=ean))

        try:
            novo_minimo = int(minimo_str)
            sucesso, msg = banco.atualizar_produto(
                ean=ean,
                nova_descricao=nova_descricao,
                novo_preco_venda=preco_str,
                nova_categoria=nova_categoria,
                novo_minimo=novo_minimo,
                id_usuario=session["usuario_id"],
            )
            flash(msg, "sucesso" if sucesso else "erro")
            if sucesso:
                return redirect(url_for("estoque"))
        except ValueError:
            flash("Preço ou estoque mínimo inválido.", "erro")
        return redirect(url_for("editar", codigo=ean))

    p = banco.consultar_produto(ean, incluir_inativo=True)
    if not p:
        flash("Produto não encontrado ou inativo.", "erro")
        return redirect(url_for("estoque"))

    return render_template(
        "edicao.html",
        produto=p,
    )


@app.post("/ajuste/<path:ean>")
@app.post("/ajuste")
@admin_obrigatorio
def ajuste(ean=None):
    validar_csrf()
    ean = codigo_produto(ean)
    delta_str = request.form.get("delta_qtd", "0").strip()
    justificativa = request.form.get("justificativa", "").strip()

    try:
        delta_qtd = int(delta_str)
    except ValueError:
        flash("Informe uma quantidade inteira válida (ex.: -3 para avaria ou 5 para sobra).", "erro")
        return redirect(url_for("editar", codigo=ean))

    sucesso, msg = banco.ajuste_manual_estoque(
        ean=ean,
        delta_qtd=delta_qtd,
        justificativa=justificativa,
        id_usuario=session["usuario_id"],
    )
    flash(msg, "sucesso" if sucesso else "erro")
    return redirect(url_for("editar", codigo=ean))


@app.post("/inativar/<path:ean>")
@app.post("/inativar")
@admin_obrigatorio
def inativar(ean=None):
    validar_csrf()
    ean = codigo_produto(ean)
    if request.form.get("confirmar") != "sim":
        flash("Confirme a inativação do produto.", "erro")
        return redirect(url_for("editar", codigo=ean))
    sucesso, msg = banco.inativar_produto(ean, id_usuario=session["usuario_id"])
    flash(msg, "sucesso" if sucesso else "erro")
    return redirect(url_for("estoque") if sucesso else url_for("editar", codigo=ean))


@app.route("/venda", methods=["GET", "POST"])
@login_obrigatorio
def venda():
    if request.method == "POST":
        validar_csrf()
        itens_json = request.form.get("itens_json", "").strip()
        try:
            itens = json.loads(itens_json, parse_float=Decimal) if itens_json else [{
                "ean": request.form.get("ean", ""),
                "qtd": request.form.get("qtd", ""),
                "preco_unitario": request.form.get("preco", "").strip(),
            }]
        except (ValueError, InvalidOperation):
            return resposta_registro(False, "Erro ao processar os itens do carrinho.", "venda")

        acao = request.form.get("acao", "vender")
        if acao not in ("reservar", "vender"):
            return resposta_registro(False, "Ação do carrinho inválida.", "venda")
        try:
            chave_envio = UUID(request.form.get("chave_envio", ""))
        except ValueError:
            return resposta_registro(False, "Envio inválido. Atualize a página e tente novamente.", "venda")
        try:
            if acao == "reservar":
                sucesso, msg = banco.registrar_pedido(
                    itens, session["usuario_id"], chave_envio, request.form.get("referencia", "").strip(),
                )
                destino = "pedidos" if sucesso else "venda"
            else:
                sucesso, msg = banco.registrar_venda_carrinho(itens, session["usuario_id"], chave_envio)
                destino = "venda"
        except psycopg.Error:
            app.logger.exception("Falha ao enviar o carrinho")
            return resposta_registro(False, "Não foi possível confirmar o envio do carrinho. Tente novamente.", "venda", 503)
        return resposta_registro(sucesso, msg, destino)

    produtos, tem_mais_produtos = banco.listar_estoque(somente_ativos=True)
    return render_template(
        "venda.html", produtos=produtos, tem_mais_produtos=tem_mais_produtos, chave_envio=uuid4(),
    )


@app.get("/pedidos")
@login_obrigatorio
def pedidos():
    pagina = pagina_solicitada()
    lista, tem_proxima = banco.listar_pedidos(pagina)
    return render_template("pedidos.html", pedidos=lista, pagina=pagina, tem_proxima=tem_proxima)


@app.post("/pedidos/<int:id_pedido>/confirmar")
@login_obrigatorio
def confirmar_pedido(id_pedido):
    validar_csrf()
    sucesso, msg = banco.confirmar_pagamento(id_pedido, session["usuario_id"])
    flash(msg, "sucesso" if sucesso else "erro")
    return redirect(url_for("pedidos"))


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8000))
    app.run(host="127.0.0.1", port=port, debug=False)
