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

---

# 6) Deploy na VPS (Hostinger) com acesso aos XMLs do escritório

A aplicação roda numa VPS pública (`srv1668962`, Ubuntu 24.04) atrás de nginx/gunicorn,
mas os XMLs ficam no servidor de arquivos do escritório (`192.168.0.52`, Windows Server /
IIS), que só é alcançável pela rede interna. Este é o roteiro usado em produção.

## 6.1 Topologia

```text
Internet
   |
   +-- VPS Hostinger 2.24.97.144  (app nfe_dominio, tailscaled, openvpn)
          |                                    ^
          | Tailscale (overlay 100.64.0.0/10)  |
          |                                    | relay/DERP
          +-- win-t4dco0d64rr  100.86.193.120  |
              (Windows Server 192.168.0.52 = servidor de arquivos + SMB)
```

Pontos importantes:

- A VPS **não tem rota** para `192.168.0.0/24`: o escritório está atrás de NAT
  (IP público `177.189.240.3`, sem port forwarding).
- O tailnet Tailscale já existia na VPS. O nó Windows `win-t4dco0d64rr` **é** o
  próprio servidor de arquivos (`tailscale ping` responde via `192.168.0.52`),
  então o share SMB fica acessível pelo IP Tailscale `100.86.193.120`.
- A rota `192.168.0.0/24` era anunciada pelo iMac `carloss-imac-pro-1` (subnet
  router). Com ele offline, a rota existe mas não há quem encaminhe o tráfego.
  Por isso o acesso é feito **direto pelo IP Tailscale do Windows**.

## 6.2 Credenciais

As credenciais SMB/VPN ficam fora do repositório:

```bash
# /root/.smbcredentials-sjudas  (chmod 600)
username=<usuario>
password=<senha>
```

## 6.3 Dependências do sistema

```bash
apt-get install -y openvpn cifs-utils
# nls_utf8 (necessario para iocharset=utf8) fica em linux-modules-extra:
apt-get install -y linux-modules-extra-$(uname -r)
printf "nls_utf8\nnls_iso8859-1\nnls_ucs2_utils\ncifs\n" > /etc/modules-load.d/cifs.conf
```

> Sem `nls_utf8` o kernel rejeita `iocharset=utf8` e **shares com acento** (ex.:
> `OneDrive - Escritorio Contabil São Judas Tadeu SS Ltda`) falham com
> `BAD_NETWORK_NAME`.

## 6.4 Montagem dos shares

Os pontos de montagem são gerenciados por unidades systemd em
`nfe_dominio/deploy/systemd/`:

| Unit                                  | Origem                                  | Ponto de montage        |
| ------------------------------------- | --------------------------------------- | ----------------------- |
| `mnt-sjudas\x2donedrive.mount`        | `//100.86.193.120/OneDrive - ...`       | `/mnt/sjudas-onedrive`  |
| `mnt-sjudas\x2dprojects.mount`        | `//100.86.193.120/Projects`             | `/mnt/sjudas-projects`  |

Instalação:

```bash
install -m 644 deploy/systemd/mnt-sjudas-onedrive.mount "/etc/systemd/system/mnt-sjudas\x2donedrive.mount"
install -m 644 deploy/systemd/mnt-sjudas-projects.mount "/etc/systemd/system/mnt-sjudas\x2dprojects.mount"
install -m 644 deploy/systemd/sjudas-mount-check.service /etc/systemd/system/
install -m 644 deploy/systemd/sjudas-mount-check.timer  /etc/systemd/system/
install -m 755 deploy/scripts/check-sjudas-mounts.sh  /usr/local/sbin/

systemctl daemon-reload
systemctl enable --now mnt-sjudas\x2donedrive.mount mnt-sjudas\x2dprojects.mount
systemctl enable --now sjudas-mount-check.timer
```

Duas armadilhas encontradas na prática:

1. **Nome de arquivo da unit**: o systemd escapa o `-` do caminho como `\x2d`.
   O arquivo precisa se chamar literalmente `mnt-sjudas\x2donedrive.mount`.
2. **`What=` sem aspas e sem escapes octais**: o systemd **não** remove aspas do
   valor (`bad UNC ("//server/share")`) e **não** entende `\303\243` para `ã`.
   Escrever o UTF-8 literal. O `mount(8)` do util-linux, ao contrário, entende
   escapes octais — por isso as duas vias divergem.

Além disso, as units usam `Requires=`/`PartOf=tailscaled.service` para garantir
a ordem de subida e remontar caso o Tailscale reconecte.

O `sjudas-mount-check.timer` roda a cada 2 minutos e remonta os shares que
tiverem caído (a sessão SMB morre quando o Tailscale reconecta).

## 6.5 Configuração da aplicação

`config/settings.json` deve apontar para o ponto de montage (não para o IP):

```json
{
  "pasta_base_downloads": "/mnt/sjudas-onedrive/08 - XMLS"
}
```

A aplicação rejeita caminhos iniciados por IP (`/192.168.0.52/...`) com a
mensagem "Pasta base parece ser um IP de rede usado como caminho local".

## 6.6 Verificação

```bash
systemctl status mnt-sjudas\x2donedrive.mount tailscaled
mount | grep sjudas
ls "/mnt/sjudas-onedrive/08 - XMLS" | head          # CNPJs
ls "/mnt/sjudas-onedrive/08 - XMLS/01002920000101"  # pastas YYYY-MM
```

## 6.7 Alternativa via OpenVPN (parcial)

Existe também uma VPN OpenVPN (roteador `RT-AC68U`, `sjudascont.ddns.net:1194`
→ `177.189.240.3`) configurada na VPS em `/etc/openvpn/sjudas.ovpn`.

O túnel sobe (usuário/senha são os mesmos do SMB), mas o roteador **não
encaminha** o tráfego do túnel para a LAN: o `PUSH_REPLY` traz
`route 192.168.0.0 255.255.255.0`, porém o ICMP e o TCP 445 para `192.168.0.52`
não chegam. Isso é configuração do lado do roteador (liberação
"clients to LAN" / ACL / ip_forward) e não da VPS. Por isso o acesso
efetivo usa Tailscale.

Detalhes do cliente OpenVPN na VPS:

- Certificado CA legado (SHA1 + RSA 1024) é rejeitado pelo OpenSSL 3.x.
  Resolver com `tls-cipher DEFAULT:@SECLEVEL=0` na config — o `OPENSSL_CONF`
  com `SECLEVEL=0` **não** é aplicado ao contexto SSL do OpenVPN.
- Serviço: `/etc/systemd/system/openvpn-sjudas.service`.
- Credenciais: `/etc/openvpn/sjudas.auth` (chmod 600).

## 6.8 Pendências conhecidas

- `carloss-imac-pro-1` (iMac do escritório, subnet router) está offline: o
  Tailscale não está rodando nessa máquina. Ao religá-lo, a rota
  `192.168.0.0/24` volta a funcionar pela VPS e o acesso direto a
  `192.168.0.52` passa a ser possível (alternativa ao IP Tailscale).
- A rota direta via Tailscale depende do nó Windows `win-t4dco0d64rr` ligado
  (o watchdog remonta o share quando ele volta).
