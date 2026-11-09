# Ajustes de segurança fiscal — NF-e de entrada

Esta versão trata exclusivamente NF-e modelo 55 de entrada do cliente selecionado.

## Regras obrigatórias

- O cliente deve estar cadastrado, ativo e ser selecionado antes do processamento.
- O CNPJ do cliente deve ser exatamente o destinatário da NF-e.
- O mesmo CNPJ não pode ser o emitente.
- XML sem destinatário, de saída, de outro destinatário ou de modelo diferente de 55 não entra na prévia nem no TXT.
- A geração direta foi desativada: é obrigatório gerar a prévia e confirmar a revisão.
- Todo item regular precisa ter acumulador inteiro, maior que zero e existente na tabela configurada.
- Regras aprendidas com ajustes ficam no escopo do cliente, evitando contaminação entre empresas.
- Na revisão, `Acumulador Atual = 0` significa que não havia regra/rota validada para o item; um valor em `Acumulador Novo` é uma sugestão que só é aplicada após a confirmação.
- Ajustes confirmados de transferência precisam usar acumulador do tipo transferência e passam a registrar uma rota exata (empresa, origem, destino e CFOP). O sistema não amplia essa decisão automaticamente para outras filiais ou rotas.
- Quando Atual e Novo são zero, não há sugestão fiscal aprovada pelos dados disponíveis; o item continua bloqueado até existir uma regra, rota ou decisão revisada.

## CFOP

Conforme a política escolhida, o TXT converte automaticamente o CFOP para a ótica de entrada:

- `5xxx` → `1xxx` (operação interna)
- `6xxx` → `2xxx` (operação interestadual)
- demais códigos são preservados

A tela de revisão e o CSV de auditoria mostram o CFOP original do XML e o CFOP de entrada.

## Cancelamentos

Eventos `110111` autorizados (`cStat` 135, 136, 151 ou 155) são associados à NF-e pela chave de acesso. O download da SEFAZ passa a preservar esses eventos na pasta `eventos`.

## Configuração segura

Copie `.env.example` para `.env`, defina uma `NFE_SECRET_KEY` longa e uma senha inicial forte. O arquivo `.env` não deve ser versionado nem compartilhado. Em HTTPS, use `NFE_COOKIE_SECURE=1`.

## Validação

```bash
python -m pytest -q
python -m compileall -q .
node --check static/js/app.js
```

O modo de linha de comando agora exige o destinatário:

```bash
python main.py --xmls ./xmls --cliente-cnpj 12345678000190 --output importacao.txt
```
