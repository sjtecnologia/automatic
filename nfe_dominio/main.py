#!/usr/bin/env python3
"""
nfe_dominio – Converte XMLs de NF-e (modelo 55) para TXT de importação
no formato "Leiaute Domínio (Excel) 2.0".

Uso:
    python main.py --xmls ./xmls --output importacao.txt
    python main.py --xmls ./xmls --output importacao.txt --verbose
    python main.py --xmls ./xmls --output importacao.txt --rules config/regras.json
"""

import argparse
import os
import re
import sys
from pathlib import Path

# Garante que src/ seja encontrado ao rodar diretamente
sys.path.insert(0, os.path.dirname(__file__))

from src.nfe_parser import parse_nfe_xml, read_nfe_event
from src.rules_engine import RulesEngine
from src.dominio_generator import gerar_txt

_DIR = Path(__file__).parent
DEFAULT_RULES = str(_DIR / "config" / "regras.json")


# ---------------------------------------------------------------------------
# Processamento
# ---------------------------------------------------------------------------

def processar(
    pasta_xml: str,
    output: str,
    rules_path: str,
    cliente_cnpj: str,
    verbose: bool = False,
    encoding: str = "cp1252",
):
    pasta = Path(pasta_xml)
    xml_files = sorted(pasta.rglob("*.xml")) + sorted(pasta.rglob("*.XML"))

    # Deduplica (rglob pode encontrar duplicatas em case-insensitive)
    xml_files = list(dict.fromkeys(xml_files))

    if not xml_files:
        print(f"[AVISO] Nenhum arquivo XML encontrado em: {pasta_xml}")
        return

    print(f"Encontrados {len(xml_files)} arquivo(s) XML.")

    engine = RulesEngine(rules_path)
    notas = []
    erros_parse = []
    cliente = re.sub(r"\D", "", str(cliente_cnpj or ""))
    if not re.fullmatch(r"\d{14}", cliente):
        raise ValueError("Informe um CNPJ de cliente válido com 14 dígitos.")

    canceladas = set()
    eventos = set()
    for xml_file in xml_files:
        evento = read_nfe_event(str(xml_file))
        if evento:
            eventos.add(xml_file)
            if evento.get("cancelado"):
                canceladas.add(re.sub(r"\D", "", str(evento.get("chave", ""))))

    for xml_file in xml_files:
        if xml_file in eventos:
            continue
        try:
            nf = parse_nfe_xml(str(xml_file))
            emitente = re.sub(r"\D", "", nf.cnpj_emit or "")
            destinatario = re.sub(r"\D", "", nf.cnpj_dest or "")
            if destinatario != cliente or emitente == cliente:
                if verbose:
                    print(f"  [IGNORADA] {xml_file.name}: não é entrada do cliente selecionado")
                continue
            if re.sub(r"\D", "", nf.chave_acesso or "") in canceladas:
                nf.situacao = 2
            notas.append(nf)
            if verbose:
                print(f"  [LIDO] {xml_file.name}  NF {nf.n_nf:>6}  {nf.razao_social_emit}")
        except Exception as exc:
            erros_parse.append((xml_file.name, str(exc)))
            print(f"  [ERRO] {xml_file.name}: {exc}")

    if not notas:
        print("Nenhuma NF-e de entrada válida para o cliente selecionado.")
        return

    pendentes = []
    for nf in notas:
        if nf.situacao == 2:
            continue
        for item in nf.itens:
            if int(engine.get_accumulator(nf, item) or 0) <= 0:
                pendentes.append(f"NF {nf.n_nf} item {item.n_item}")
    if pendentes:
        raise ValueError(
            "Geração bloqueada: itens sem acumulador válido: " + ", ".join(pendentes[:10])
        )

    print(f"\nGerando TXT com {len(notas)} nota(s)...\n")

    stats = gerar_txt(
        notas=notas,
        rules_engine=engine,
        output_path=output,
        encoding=encoding,
        incluir_cabecalho=True,
        verbose=verbose,
    )

    # ------------------------------------------------------------------
    # Relatório final
    # ------------------------------------------------------------------
    sep = "=" * 55
    print(f"\n{sep}")
    print(" RESULTADO DO PROCESSAMENTO")
    print(sep)
    print(f"  Notas processadas : {stats['notas_processadas']}")
    print(f"  Itens no TXT      : {stats['itens_gerados']}")
    print(f"  Notas canceladas  : {stats['notas_canceladas']}")
    print(f"  Erros de leitura  : {len(erros_parse)}")
    print(f"  Arquivo gerado    : {output}")
    print(sep)

    if stats["alertas"]:
        print(f"\n[ATENÇÃO] {len(stats['alertas'])} item(ns) usaram acumulador padrão.")
        print("  Estes itens podem precisar de regra específica em config/regras.json:")
        for alerta in stats["alertas"][:20]:   # exibe no máximo 20
            print(f"    • {alerta}")
        if len(stats["alertas"]) > 20:
            print(f"    ... e mais {len(stats['alertas']) - 20} alerta(s).")

    if erros_parse:
        print(f"\n[ERRO] Arquivos que não puderam ser lidos:")
        for nome, msg in erros_parse:
            print(f"    • {nome}: {msg}")

    print()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        prog="nfe_dominio",
        description=(
            "Converte XMLs de NF-e modelo 55 para TXT no formato\n"
            "'Leiaute Domínio (Excel) 2.0' – Notas Fiscais de Entradas."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Exemplos:
  python main.py --xmls ./xmls_jan --cliente-cnpj 12345678000190 --output jan_2026.txt
  python main.py --xmls ./xmls --cliente-cnpj 12345678000190 --output saida.txt --verbose

Após gerar o TXT, importe no Domínio:
  Utilitários > Importação > Importador > Importar
  Tipo: TXT | Conjunto de dados: Notas Fiscais de Entradas (Leiaute Domínio - Excel) (2.0)
        """,
    )

    parser.add_argument(
        "--xmls", "-x",
        required=True,
        metavar="PASTA",
        help="Pasta contendo os XMLs das NF-e (busca recursiva).",
    )
    parser.add_argument(
        "--output", "-o",
        required=True,
        metavar="ARQUIVO.TXT",
        help="Arquivo TXT de saída.",
    )
    parser.add_argument(
        "--cliente-cnpj", "-c",
        required=True,
        metavar="CNPJ",
        help="CNPJ destinatário; somente as NF-e de entrada deste cliente serão processadas.",
    )
    parser.add_argument(
        "--rules", "-r",
        default=DEFAULT_RULES,
        metavar="REGRAS.JSON",
        help=f"Arquivo JSON com regras de acumuladores. Padrão: {DEFAULT_RULES}",
    )
    parser.add_argument(
        "--verbose", "-v",
        action="store_true",
        help="Exibe detalhes de cada item processado.",
    )
    parser.add_argument(
        "--encoding",
        default="cp1252",
        choices=["cp1252", "utf-8", "utf-8-sig", "latin-1"],
        help="Encoding do arquivo TXT de saída. Padrão: cp1252 (Windows).",
    )

    args = parser.parse_args()

    # Validações
    if not os.path.isdir(args.xmls):
        print(f"[ERRO] Pasta não encontrada: {args.xmls}")
        sys.exit(1)

    if not os.path.isfile(args.rules):
        print(f"[ERRO] Arquivo de regras não encontrado: {args.rules}")
        sys.exit(1)

    # Garante que o diretório de saída existe
    output_dir = os.path.dirname(os.path.abspath(args.output))
    os.makedirs(output_dir, exist_ok=True)

    processar(
        pasta_xml=args.xmls,
        output=args.output,
        rules_path=args.rules,
        cliente_cnpj=args.cliente_cnpj,
        verbose=args.verbose,
        encoding=args.encoding,
    )


if __name__ == "__main__":
    main()
