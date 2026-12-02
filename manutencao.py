import argparse
import logging
import os
import shutil
import subprocess
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from time import perf_counter, sleep
from urllib.request import ProxyHandler, build_opener
from uuid import uuid4

import psycopg
from dotenv import load_dotenv
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

PASTA_DADOS = Path(__file__).resolve().parent / ".sisstock"


def conexao_local():
    configuracao = os.environ.get("DATABASE_URL")
    if not configuracao:
        raise RuntimeError("Configure DATABASE_URL para usar a manutenção local.")
    parametros = conninfo_to_dict(configuracao)
    parametros.setdefault("host", "127.0.0.1")
    for campo in ("host", "hostaddr"):
        if parametros.get(campo) and parametros[campo] not in ("localhost", "127.0.0.1", "::1"):
            raise RuntimeError("A manutenção aceita somente PostgreSQL local.")
    if parametros.get("service"):
        raise RuntimeError("Informe a conexão local diretamente em DATABASE_URL.")
    return parametros


def ferramenta(nome):
    if caminho := shutil.which(nome):
        return caminho
    base = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "PostgreSQL"
    instalacoes = [p for p in base.iterdir() if p.is_dir() and p.name.isdecimal()] if base.exists() else []
    for pasta in sorted(instalacoes, key=lambda p: int(p.name), reverse=True):
        executavel = pasta / "bin" / f"{nome}.exe"
        if executavel.is_file():
            return str(executavel)
    raise RuntimeError(f"{nome} não encontrado. Adicione a pasta bin do PostgreSQL ao PATH.")


def executar_postgres(nome, parametros, *argumentos):
    publicos = parametros.copy()
    senha = publicos.pop("password", None)
    ambiente = os.environ.copy()
    if senha is not None:
        ambiente["PGPASSWORD"] = senha
    subprocess.run(
        [ferramenta(nome), "--no-password", "--dbname", make_conninfo(**publicos), *argumentos],
        env=ambiente, check=True, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )


def verificar_backup(arquivo, parametros):
    if not arquivo.is_file():
        raise RuntimeError("Arquivo de backup não encontrado.")
    temporario = "sisstock_restore_" + uuid4().hex
    destino = {**parametros, "dbname": temporario}
    identificador = sql.Identifier(temporario)
    with psycopg.connect(**parametros, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(identificador))
        try:
            executar_postgres("pg_restore", destino, "--exit-on-error", "--single-transaction",
                              "--no-owner", "--no-privileges", str(arquivo))
            with psycopg.connect(**destino) as restaurada:
                restaurada.execute("SELECT id FROM produto LIMIT 1")
                restaurada.execute("SELECT id FROM venda LIMIT 1")
                restaurada.execute("SELECT id FROM auditoria LIMIT 1")
        finally:
            conn.execute(sql.SQL("DROP DATABASE {}").format(identificador))


def criar_backup(pasta, verificar):
    parametros = conexao_local()
    pasta.mkdir(parents=True, exist_ok=True)
    nome = datetime.now().strftime("SisStock-%Y%m%d-%H%M%S-%f")
    arquivo = pasta / f"{nome}.dump"
    parcial = pasta / f"{nome}.parcial"
    try:
        executar_postgres("pg_dump", parametros, "--format=custom", "--file", str(parcial))
        if verificar:
            verificar_backup(parcial, parametros)
        parcial.rename(arquivo)
    finally:
        parcial.unlink(missing_ok=True)
    return arquivo


def monitorar(porta, intervalo, uma_vez=False, backup_diario=None):
    PASTA_DADOS.mkdir(exist_ok=True)
    logger = logging.getLogger("sisstock.monitor")
    logger.setLevel(logging.INFO)
    handler = RotatingFileHandler(PASTA_DADOS / "monitor.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    acesso_local = build_opener(ProxyHandler({}))
    anterior = None
    try:
        while True:
            inicio = perf_counter()
            try:
                with acesso_local.open(f"http://127.0.0.1:{porta}/saude", timeout=5) as resposta:
                    estado = "ok" if resposta.status == 200 and b'"ok"' in resposta.read(256) else "indisponível"
                    if estado == "ok" and perf_counter() - inicio >= 2:
                        estado = "lento"
            except OSError:
                estado = "indisponível"
            if estado != anterior:
                logger.log(logging.INFO if estado == "ok" else logging.WARNING, "SisStock %s", estado)
                print(f"SisStock {estado}", flush=True)
                anterior = estado
            if backup_diario and estado != "indisponível":
                pref = datetime.now().strftime("SisStock-%Y%m%d-")
                if not any(backup_diario.glob(pref + "*.dump")):
                    try:
                        arquivo = criar_backup(backup_diario, verificar=False)
                        logger.info("Backup diário criado: %s", arquivo.name)
                    except (RuntimeError, OSError, subprocess.CalledProcessError, psycopg.Error):
                        logger.warning("Falha ao criar backup diário")
            if uma_vez:
                return
            sleep(intervalo)
    finally:
        logger.removeHandler(handler)
        handler.close()


def main():
    load_dotenv()
    parser = argparse.ArgumentParser(description="Backup e monitoramento local do SisStock")
    acoes = parser.add_subparsers(dest="acao", required=True)
    backup = acoes.add_parser("backup")
    backup.add_argument("--pasta", type=Path, default=PASTA_DADOS / "backups")
    backup.add_argument("--verificar", action="store_true")
    verificar = acoes.add_parser("verificar")
    verificar.add_argument("arquivo", type=Path)
    monitor = acoes.add_parser("monitor")
    monitor.add_argument("--intervalo", type=int, default=60)
    monitor.add_argument("--uma-vez", action="store_true")
    monitor.add_argument("--backup-diario", action="store_true")
    args = parser.parse_args()

    try:
        if args.acao == "backup":
            print(criar_backup(args.pasta, args.verificar))
        elif args.acao == "verificar":
            verificar_backup(args.arquivo, conexao_local())
            print("Restauração de teste concluída. O banco do aplicativo foi preservado.")
        else:
            if args.intervalo < 1:
                parser.error("--intervalo deve ser maior que zero")
            pasta = PASTA_DADOS / "backups" if args.backup_diario else None
            monitorar(int(os.environ.get("PORT", "8000")), args.intervalo, args.uma_vez, pasta)
    except subprocess.CalledProcessError as erro:
        parser.exit(1, (erro.stderr or "A ferramenta do PostgreSQL falhou.").strip() + "\n")
    except (RuntimeError, psycopg.Error, OSError) as erro:
        parser.exit(1, str(erro) + "\n")
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
