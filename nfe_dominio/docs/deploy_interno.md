# Deploy interno no servidor de arquivos

Este sistema pode rodar no mesmo servidor usado para armazenamento dos XMLs e pastas de clientes.

## 1) Banco PostgreSQL

Criar banco e schema inicial:

```bash
PGPASSWORD='Mo2505' /usr/local/opt/libpq/bin/createdb -h localhost -U postgres nfe_dominio
PGPASSWORD='Mo2505' /usr/local/opt/libpq/bin/psql -h localhost -U postgres -d nfe_dominio -f db/init_postgres.sql
```

## 2) Variáveis de ambiente

Use o arquivo `.env` com base em `.env.example`:

- `NFE_HOST=0.0.0.0` para aceitar acesso da rede interna.
- `NFE_OPEN_BROWSER=0` para evitar abrir navegador no servidor.
- parâmetros `DB_*` para conexão com PostgreSQL.

## 3) Subir aplicação

```bash
cd nfe_dominio
/usr/local/bin/python3.11 app.py
```

Acesso na rede interna:

```text
http://IP_DO_SERVIDOR:5050
```

## 4) Recomendação para uso interno

- Criar usuário de sistema dedicado para rodar o serviço.
- Manter pasta `certs/` com permissões restritas.
- Liberar firewall apenas para a rede do escritório.
- Executar atrás de proxy interno (Nginx/Caddy) quando possível.

## 5) Próximo passo recomendado

Migrar persistência de `config/clientes.json` e `config/regras.json` para PostgreSQL com fallback controlado.
