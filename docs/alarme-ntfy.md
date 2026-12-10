# Plano de implementação: alarmes com ntfy auto-hospedado

Documento preparado para posterior utilização pelo **Kimi Code no VS Code**.

Data do plano: 10 de dezembro de 2026.

## 1. Objetivo

Integrar o detector de latidos/uivos existente a um servidor **ntfy auto-hospedado**, enviando alertas para dispositivos Android com o aplicativo ntfy instalado pelo **F-Droid**.

A solução deve:

- funcionar sem Play Store e sem Firebase/FCM;
- reutilizar o `cloudflared` e o Cloudflare Tunnel já existentes no servidor;
- não exigir IP público fixo, DDNS ou redirecionamento de portas no roteador;
- impedir acesso anônimo aos alertas;
- manter câmera, RTSP e administração da câmera restritos à rede local;
- separar as credenciais do detector e dos celulares;
- evitar alterações desnecessárias nos demais serviços do servidor.

## 2. Parâmetros conhecidos

- IP local do servidor: `192.168.1.5`.
- Porta local do ntfy: `2586`.
- Porta interna do contêiner ntfy: `80`.
- Tópico dos alertas: `alertas-caes`.
- Hostname público: substituir todas as ocorrências de `ntfy.seudominio.com` pelo hostname real.
- O ntfy será adicionado ao Compose existente do detector.
- O `cloudflared` já está instalado e atende outros serviços. **Não adicionar outro serviço `cloudflared` ao Compose do detector.**

## 3. Arquitetura

```text
Detector ──► http://ntfy:80/alertas-caes
                  │
                  ▼
             ntfy no Compose
                  │
                  │ 192.168.1.5:2586
                  ▼
        cloudflared já existente
                  │
                  ▼
       Cloudflare Tunnel existente
                  │
                  ▼
    https://ntfy.seudominio.com
                  │
                  ▼
          Android com ntfy/F-Droid
```

Fluxos distintos:

- **Detector → ntfy:** rede interna do Compose, usando o nome do serviço `ntfy`.
- **cloudflared → ntfy:** `http://192.168.1.5:2586`.
- **Android → ntfy:** hostname HTTPS público, sem porta `:2586`.

O detector containerizado **não deve usar `127.0.0.1`** para alcançar o ntfy, pois esse endereço apontaria para o próprio contêiner do detector.

## 4. Instruções para o Kimi Code

Antes de editar:

1. Localizar o arquivo Compose efetivamente utilizado pelo detector.
2. Identificar o nome real do serviço do detector; os exemplos usam `detector`.
3. Ler o Compose e os arquivos de ambiente atuais sem sobrescrever configurações existentes.
4. Verificar se já existe um serviço, volume, porta ou contêiner chamado `ntfy`.
5. Não alterar nem reiniciar o `cloudflared` existente automaticamente.
6. Não inserir tokens, senhas ou credenciais reais em arquivos versionados.
7. Fazer alterações incrementais e apresentar um resumo dos arquivos modificados.

Arquivos previstos:

```text
<compose-existente>          # edição incremental
./ntfy/server.yml            # novo
./.env                       # somente local, sem versionamento
./.env.example               # placeholders, sem segredos
./.gitignore                 # proteger .env e dados locais
<código-do-detector>         # integração com o envio de alertas
```

## 5. Alteração no Compose

Trecho de referência, a ser adaptado ao Compose existente:

```yaml
services:
  detector:
    # Manter toda a configuração atual e acrescentar/integrar:
    env_file: .env
    environment:
      # Sem o sufixo do tópico: o NtfyNotifier já concatena NTFY_TOPIC.
      # O ponto final em "ntfy." evita que o search domain do host
      # resolva o nome pelo DNS público em vez do DNS interno do Docker.
      NTFY_URL: http://ntfy.:80
    depends_on:
      - ntfy

  ntfy:
    image: binwiederhier/ntfy:v2.38.4
    container_name: ntfy
    restart: unless-stopped
    command: serve
    volumes:
      - ./ntfy/server.yml:/etc/ntfy/server.yml:ro
      - ./ntfy/data:/var/lib/ntfy
      - ./ntfy/cache:/var/cache/ntfy
    ports:
      - "192.168.1.5:2586:80"
```

Observações:

- Não acrescentar `cloudflared` a este Compose.
- Não alterar a publicação para `0.0.0.0:2586` ou simplesmente `2586:80` sem necessidade.
- Não configurar redirecionamento da porta `2586` no roteador.
- `depends_on` controla a ordem de inicialização, mas não garante que o ntfy esteja pronto. O detector deve tratar indisponibilidade e falhas de publicação.
- A versão do ntfy está fixada para permitir atualizações controladas. Antes de uma futura atualização, consultar as notas de versão e de segurança.

## 6. Configuração do ntfy

Criar `./ntfy/server.yml`:

```yaml
base-url: "https://ntfy.seudominio.com"
listen-http: ":80"

cache-file: "/var/cache/ntfy/cache.db"
cache-duration: "12h"

auth-file: "/var/lib/ntfy/auth.db"
auth-default-access: "deny-all"
enable-login: true

# Não encaminhar solicitações ao ntfy.sh:
upstream-base-url: ""

# O acesso externo passa pelo Cloudflare Tunnel:
behind-proxy: true
proxy-forwarded-header: "X-Forwarded-For"
```

O `base-url` deve permanecer com o endereço HTTPS público mesmo quando o detector publica internamente por HTTP.

Não habilitar anexos ou Web Push nesta etapa. Os alertas iniciais devem conter apenas informações necessárias, como tipo de evento, horário e confiança da detecção.

## 7. Cloudflare Tunnel existente

### Túnel gerenciado pelo painel

Adicionar um **Public Hostname** ao túnel existente:

```text
Subdomínio: ntfy
Domínio: seudominio.com
Tipo de serviço: HTTP
URL de origem: 192.168.1.5:2586
```

Origem completa:

```text
http://192.168.1.5:2586
```

Não criar outro túnel e não utilizar `localhost` ou `127.0.0.1` como origem.

### Túnel gerenciado por arquivo local

Fazer backup da configuração antes de editá-la. Acrescentar a regra do ntfy **antes do catch-all**, preservando todas as regras existentes:

```yaml
ingress:
  # Manter aqui todas as regras atuais dos outros serviços.

  - hostname: ntfy.seudominio.com
    service: http://192.168.1.5:2586

  # O catch-all deve permanecer por último.
  - service: http_status:404
```

Aplicar o procedimento de recarga/reinício já adotado no servidor, sem interromper desnecessariamente os demais serviços.

## 8. Cloudflare Access

Antes dos testes do Android, verificar se uma política existente abrange:

- `ntfy.seudominio.com`;
- `*.seudominio.com`;
- ou todo o domínio.

Um login interativo do Cloudflare Access pode impedir a conexão do aplicativo.

Para a implantação inicial, a opção mais simples é não aplicar Access ao hostname do ntfy e manter a autenticação obrigatória do próprio ntfy.

Como proteção adicional opcional, usar **Access Service Auth** e configurar no aplicativo Android os cabeçalhos personalizados:

```text
CF-Access-Client-Id
CF-Access-Client-Secret
```

Não registrar os valores dessas credenciais neste documento ou no repositório. Mesmo com Access, manter usuário e senha do ntfy.

## 9. Usuários, ACL e token

Subir o ntfy:

```bash
docker compose up -d ntfy
```

Criar administrador, usuário exclusivo do detector e um usuário por celular:

```bash
docker compose exec ntfy ntfy user add --role=admin admin
docker compose exec ntfy ntfy user add detector-audio
docker compose exec ntfy ntfy user add celular-1
```

Aplicar permissões mínimas:

```bash
docker compose exec ntfy ntfy access \
  detector-audio alertas-caes write-only

docker compose exec ntfy ntfy access \
  celular-1 alertas-caes read-only
```

Resultado esperado:

- `detector-audio`: publica, mas não lê o histórico;
- `celular-1`: lê/recebe, mas não publica;
- anônimos: sem acesso;
- `admin`: administração.

Gerar o token do detector:

```bash
docker compose exec ntfy ntfy token add \
  --label="detector-yamnet" detector-audio
```

Armazenar o valor somente no `.env` local:

```dotenv
NTFY_TOKEN=tk_SUBSTITUA_PELO_TOKEN_REAL
```

O `.env.example` deve conter apenas:

```dotenv
NTFY_TOKEN=tk_SUBSTITUA_LOCALMENTE
```

Proteger o arquivo real:

```bash
chmod 600 .env
```

Adicionar ao `.gitignore`, se ainda não estiverem presentes:

```gitignore
.env
ntfy/data/
ntfy/cache/
```

## 10. Integração com o detector

Exemplo de função Python:

```python
import os
import requests


def enviar_alerta(tipo_som: str, probabilidade: float) -> None:
    url = os.environ["NTFY_URL"]
    token = os.environ["NTFY_TOKEN"]

    mensagem = (
        f"{tipo_som} detectado com "
        f"{probabilidade:.0%} de confiança."
    )

    resposta = requests.post(
        url,
        data=mensagem.encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Title": "Alerta da camera",
            "Priority": "high",
            "Tags": "dog",
        },
        timeout=(2, 5),
    )
    resposta.raise_for_status()
```

Requisitos de implementação:

- chamar o envio somente depois que a lógica de classificação confirmar o evento;
- implementar cooldown configurável para evitar uma sequência de alertas durante o mesmo episódio;
- capturar `requests.RequestException` e registrar a falha sem expor o token;
- não bloquear indefinidamente a análise de áudio;
- não criar tentativas infinitas nem uma fila ilimitada;
- evitar alertas duplicados após reconexão;
- não incluir credenciais RTSP, endereços internos ou dados sensíveis no corpo da notificação;
- não registrar tokens ou cabeçalhos `Authorization` nos logs.

## 11. Configuração do Android

Instalar o ntfy pelo cliente oficial do F-Droid e configurar:

```text
Servidor: https://ntfy.seudominio.com
Tópico: alertas-caes
Usuário: celular-1
Senha: senha correspondente
```

Não acrescentar `/alertas-caes` ao endereço do servidor.

No Android:

- conceder permissão de notificações;
- permitir execução em segundo plano;
- revisar a otimização de bateria para o ntfy;
- habilitar o aviso de perda de conexão no aplicativo;
- testar com Wi-Fi e dados móveis.

## 12. Validação

### Health check local

```bash
curl http://192.168.1.5:2586/v1/health
```

### Health check pelo túnel

```bash
curl https://ntfy.seudominio.com/v1/health
```

### Publicação anônima deve ser bloqueada

```bash
curl -i \
  -d "teste" \
  https://ntfy.seudominio.com/alertas-caes
```

Resultado esperado: `403 Forbidden`.

### Publicação autenticada

Executar no servidor, após carregar o token localmente sem exibi-lo nos logs:

```bash
curl -i \
  -H "Authorization: Bearer ${NTFY_TOKEN}" \
  -H "Title: Teste do alarme" \
  -H "Priority: high" \
  -d "Evento de teste do detector." \
  https://ntfy.seudominio.com/alertas-caes
```

### Testes funcionais

1. Publicar pelo detector e receber no Android.
2. Testar o Android com Wi-Fi desligado, usando dados móveis.
3. Reiniciar o celular e verificar a reconexão.
4. Testar após período em modo de economia de energia.
5. Reiniciar o contêiner ntfy e confirmar que o detector trata a indisponibilidade.
6. Verificar se eventos durante uma indisponibilidade breve não geram loop ou travamento.
7. Confirmar que os outros serviços do Cloudflare Tunnel continuam funcionando.

### Diagnóstico

- Health local funciona e externo retorna `502`: verificar origem e alcance de `192.168.1.5:2586` pelo `cloudflared`.
- Redirecionamento para página de login: verificar Cloudflare Access.
- Publicação anônima retorna `403`: comportamento esperado.
- Aplicativo não recebe, mas a publicação autenticada funciona: verificar usuário, tópico, permissões do Android, bateria e conexão WebSocket.

Logs úteis:

```bash
docker compose logs --tail=100 ntfy
docker compose logs --tail=100 detector
```

Consultar os logs do `cloudflared` pelo método já utilizado no servidor, sem alterar sua configuração.

## 13. Critérios de aceite

A implementação estará concluída quando:

- o detector publicar em `http://ntfy:80/alertas-caes`;
- o Android receber pelo hostname HTTPS usando dados móveis;
- o acesso anônimo estiver bloqueado;
- detector e celular tiverem permissões distintas e mínimas;
- nenhum segredo estiver versionado;
- nenhuma porta tiver sido aberta no roteador;
- nenhum segundo `cloudflared` tiver sido criado;
- os serviços existentes do túnel permanecerem operacionais;
- o detector continuar analisando áudio mesmo quando o envio de uma notificação falhar.

## 14. Operação e segurança

- Fazer backup de `ntfy/data`, especialmente do banco de autenticação.
- Atualizar o ntfy de forma controlada, consultando as notas de segurança.
- Não mudar automaticamente para uma imagem `latest`.
- Revogar e substituir tokens se houver exposição.
- Criar um usuário separado para cada novo celular.
- Manter as notificações sem áudio e imagens sensíveis inicialmente.
- Considerar que a Cloudflare participa do caminho HTTPS e termina a conexão TLS externa.
- Não expor RTSP, interface da câmera ou administração do servidor por esse novo hostname.

## 15. Registro da implantação (2026-12-10)

Implantação concluída e validada no `srv2`:

- **Hostname real:** `ntfy.nosotros.ong.br`, configurado em `ntfy/server.yml`.
- **DNS interno do Docker:** `NTFY_URL=http://ntfy.:80` no `docker-compose.yml`. O `resolv.conf` dos contêineres herda `search nosotros.ong.br` e `options ndots:2` do host; sem o ponto final, a consulta a `ntfy` resolvia `ntfy.nosotros.ong.br` (Cloudflare) em vez do contêiner local. O mesmo comportamento ocorre no SWAG.
- **Proxy local (SWAG):** em `~/.config/swag/nginx/proxy-confs/ntfy.subdomain.conf`, o upstream usa `set $upstream_app 192.168.1.5; set $upstream_port 2586;` (o nome `ntfy` não resolve para o contêiner a partir do SWAG, e a porta publicada existe apenas no IP do host).
- **Credenciais locais:** senhas de `admin`, `detector-audio` e `celular-1` salvas em `~/.config/latidos/ntfy-credenciais.txt` no `srv2` (permissão `600`), junto ao backup do `.env` (`env.bak-*`).
- **Android (F-Droid):** assinatura de `alertas-caes` com `celular-1`, protocolo WebSockets ativado (suportado pelo `proxy.conf` do SWAG e pelo Cloudflare Tunnel), otimização de bateria desativada e permissão de alarmes exatos concedida. Entrega com som validada com o app minimizado.

## Referências oficiais

- [Configuração do ntfy](https://docs.ntfy.sh/config/)
- [Notas de versão do ntfy](https://docs.ntfy.sh/releases/)
- [Aplicativo ntfy para Android](https://docs.ntfy.sh/subscribe/phone/)
- [Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/)
