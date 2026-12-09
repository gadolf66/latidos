# latidos

Detector contínuo de latidos e uivos com câmera TP-Link Tapo TC70 (RTSP) e YAMNet
em TFLite/LiteRT, empacotado em Docker Compose. Diferencia, como primeira
aproximação, latidos fortes/próximos de fracos/distantes combinando a classe
do classificador com intensidade e contraste contra o ruído de fundo.

O documento central é o [plano de implementação](docs/Plano%20de%20implementação%20-%20detector%20TC70.md),
com arquitetura, decisões, resultados medidos etapa por etapa e pendências
de calibração (Etapa 8).

## Estrutura

```
app/            código da aplicação (main, audio, model, loudness, events, notifiers, config)
models/         yamnet.tflite + mapa de classes + checksums (SHA-256)
tests/          testes unitários/integração e scripts de validação
docs/           plano de implementação
systemd/        unidade opcional para subir o compose no boot
Dockerfile.dell imagem de produção (python 3.11 + tflite-runtime, compatível com CPUs sem SSE4)
Dockerfile      variante com ai-edge-litert para hardware moderno
docker-compose.yml
```

## Subir o serviço (alvo: servidor Dell/srv2)

```bash
git clone https://github.com/gadolf66/latidos.git && cd latidos
cp .env.example .env   # preencher RTSP_URL (e NTFY_* quando calibrado)
chmod 600 .env
docker compose build
docker compose up -d
docker compose logs -f detector
docker compose ps      # status + healthcheck
```

## Rodar os testes (63 testes, rodam em container)

```bash
bash tests/rodar_testes.sh          # unitários + integração (HTTP local, WAVs rotulados)
bash tests/rodar_validacao.sh       # inspeciona o modelo e pontua os WAVs rotulados
```

Validação ao vivo com a câmera (precisa de `~/.config/latidos/camera.env`
com RTSP_USER/RTSP_PASSWORD e acesso à rede da câmera):

```bash
CAPTURE_SECONDS=30 bash tests/rodar_captura_real.sh
```

## Trabalhando remotamente (outra máquina, outra rede)

O detector de produção roda no `srv2` (rede local da câmera). Duas opções:

1. **Rodar os testes no próprio srv2 via SSH** — recomendada: nada a
   instalar, e o srv2 já alcança a câmera:

   ```bash
   ssh <usuario>@srv2
   cd <repositorio> && git pull
   IMAGE=latidos-detector:local bash tests/rodar_testes.sh
   ```

   (o `IMAGE=` alinha a tag da imagem com a do `docker compose`; os scripts
   usam `latidos-detector:etapa3` por padrão)

2. **Na máquina remota com VPN** para a rede da câmera — `git clone`,
   copiar `camera.env` e build local, como na seção acima.

**Sessões simultâneas da câmera:** o serviço de produção já mantém uma
sessão RTSP; um teste ao vivo abre uma segunda. A TC70 costuma permitir
2–3 clientes — se um teste falhar na conexão, tente após parar o container
(`docker compose stop detector`) ou aguarde.

## Segredos

- `.env` (RTSP_URL, NTFY_TOPIC) e `~/.config/latidos/camera.env` **não são
  versionados**; mantenha permissão 600.
- O tópico ntfy funciona como senha: longo e difícil de adivinhar.
- Logs nunca exibem credenciais da URL (mascaramento em `app/config.py`).

## Estado atual

Serviço em produção no srv2 em **modo de observação** (`NOTIFIER=none`):
coletando dados para calibração dos limiares (Etapa 8 do plano). Notificações
ntfy serão habilitadas após a calibração. Limites iniciais do compose
(`cpus: "1.5"`, `mem_limit: 384m`) devem ser revalidados após o teste de
operação prolongada (72 h, plano §9).
