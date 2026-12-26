# Tutorial: abertura com IA (Gemini + TTS)

Na hora de cada postagem, o daemon envia o corte ao Gemini, recebe título,
legenda, gancho, texto de tela e o segundo do melhor frame, narra o gancho com
o Gemini TTS e monta uma abertura com ffmpeg antes do corte. Este tutorial
cobre:

1. criar a chave no Google AI Studio;
2. ver os limites grátis no painel;
3. colocar a chave no servidor e instalar o que falta;
4. escolher a voz de ouvido e ensaiar sem publicar;
5. ativar, acompanhar e desligar.

> Os nomes de menus do AI Studio mudam com alguma frequência. Se algum botão
> não estiver exatamente onde está escrito, procure pelo nome parecido, porque
> o fluxo é o mesmo.

---

## 1. Criar a chave no Google AI Studio

1. Acesse [aistudio.google.com](https://aistudio.google.com/) com uma conta
   Google (pode ser a mesma do canal ou outra; a chave não tem relação com o
   YouTube).
2. Aceite os termos na primeira entrada.
3. No menu da esquerda, clique em **Get API key** (ou **API keys**).
4. Clique em **Create API key**. O AI Studio pede um projeto do Google Cloud:
   - escolha o projeto que você já criou para o YouTube (ex.:
     `publicador-cortes`), **ou**
   - deixe ele criar um projeto novo (ex.: "Gemini API"). As duas opções
     funcionam.
5. Copie a chave (começa com `AIza...`). Trate como senha: quem tiver a chave
   gasta a sua cota.

**Para continuar no plano grátis:** não ative o faturamento (billing) nesse
projeto. Sem billing, a chave fica no **Free tier** e nada é cobrado. Se a
cota acabar, as chamadas são recusadas (erro 429) e o daemon posta sem
abertura naquele dia.

> **Privacidade:** no plano grátis o Google pode usar o que é enviado (o
> corte e os textos) para melhorar os produtos dele. Para cortes que já vão
> ser públicos no YouTube, isso costuma não ser problema, mas vale saber.

---

## 2. Ver os limites grátis no painel

Os limites do Free tier são por **projeto** e por **modelo**, em três medidas:
**RPM** (requisições por minuto), **TPM** (tokens por minuto) e **RPD**
(requisições por dia; o dia vira à meia-noite do horário do Pacífico, por
volta de 4h/5h da manhã em Brasília).

1. No AI Studio, abra **Dashboard** (menu da esquerda) → **Usage** (às vezes
   aparece como **Usage and billing** ou **Rate limits**).
2. Selecione o projeto da chave no topo.
3. A aba de **Rate limits** mostra, para cada modelo, o limite do seu plano e
   quanto já foi usado. Os dois que importam aqui:
   - `gemini-3.8-flash`: o que assiste ao corte (1 chamada por postagem);
   - `gemini-3.8-flash-tts`: a narração (1 chamada por postagem).
4. A página oficial com a tabela de limites por plano é
   <https://ai.google.dev/gemini-api/docs/rate-limits>. Os números mudam de
   tempos em tempos, então confira lá ou no painel, não neste arquivo.

**Quanto o daemon gasta:** 1 chamada de cada modelo por vídeo postado (2 se o
Google devolver erro temporário e ele tentar de novo). Com um vídeo por dia, o
uso fica muito abaixo de qualquer limite diário do Free tier. Um corte de 3
minutos vira algo como 50 mil tokens de entrada no Flash.

> **Atenção ao TTS grátis:** no fim de 2026 houve relatos no fórum do Google
> de erro **403** no TTS para algumas contas do Free tier, mesmo sem uso. Se
> o log mostrar `HTTP 403` na narração, o daemon segue postando sem abertura
> e nada quebra. Nesse caso, confira no painel (passo 3) se o modelo de TTS
> aparece com limite maior que zero para o seu projeto.

---

## 3. Colocar a chave no servidor

### 3.1 Atualizar o código e as dependências

O código do serviço fica em **`/opt/publicador/app`** (é dali que o systemd
roda). Os dados e credenciais ficam em `/opt/publicador/data`. Para confirmar
de onde o serviço roda:

```bash
systemctl cat publicador.service | grep -E "WorkingDirectory|ExecStart"
```

Pelo SSH (`ssh davi@192.168.0.103`):

```bash
cd /opt/publicador/app
sudo -u publicador git pull
sudo -u publicador uv sync      # o mesmo comando da instalação (TUTORIAL.md, 3.2)
```

O `uv sync` instala o **Pillow** (desenha o texto da abertura), a única
dependência nova.

### 3.2 Instalar o ffmpeg

```bash
sudo apt update
sudo apt install -y ffmpeg
ffmpeg -version | head -1
```

A fonte do texto (Anton) já vem dentro do projeto, então não precisa instalar
fonte nenhuma.

### 3.3 Gravar a chave

A chave fica em `/opt/publicador/data/gemini_api_key.txt`, junto das outras
credenciais e **fora** da pasta do Samba (assim ninguém da rede lê pelo P:).

```bash
sudo -u publicador nano /opt/publicador/data/gemini_api_key.txt
# cole a chave numa linha só, salve com Ctrl+O, Enter, saia com Ctrl+X
sudo chmod 600 /opt/publicador/data/gemini_api_key.txt
sudo ls -l /opt/publicador/data/gemini_api_key.txt   # dono publicador, -rw-------
```

Alternativa: a variável de ambiente `GEMINI_API_KEY` tem prioridade sobre o
arquivo (útil para testar no PC, ver seção 4.3).

---

## 4. Escolher a voz e ensaiar sem publicar

Nada desta seção publica vídeo, mexe em "a postar" ou reinicia o serviço.

### 4.1 Comparar vozes de ouvido

```bash
cd /opt/publicador/app
sudo -u publicador .venv/bin/python scripts/testar_vozes.py --saida /srv/publicador/vozes
```

Gera a mesma frase em 5 vozes (Fenrir, Puck, Orus, Sadachbia, Algenib) em
`P:\vozes`, uma a cada ~20 s para não estourar o limite por minuto. Ouça pelo
Windows e escolha. Opções:

```bash
# outras vozes, outra frase, outro estilo
sudo -u publicador .venv/bin/python scripts/testar_vozes.py \
    --saida /srv/publicador/vozes \
    --vozes Kore Charon Gacrux Iapetus Alnilam \
    --frase "Ninguém esperava o que ele respondeu depois disso." \
    --estilo "narrador calmo e misterioso, voz grave"
```

A lista completa das 30 vozes está no topo de `scripts/testar_vozes.py`.
Depois de escolher, pode apagar a pasta `P:\vozes`.

### 4.2 Ensaiar a abertura num corte real

```bash
sudo -u publicador .venv/bin/python scripts/testar_abertura.py \
    "/srv/publicador/a postar/NOME DO CORTE.mp4" --saida /srv/publicador/teste
```

O script **só lê** o vídeo da fila (não move, não apaga) e grava em
`P:\teste` o vídeo com abertura e o `.json` com título, legenda, gancho,
texto e segundo. Ele usa o `config.json` de verdade, então dá para testar voz
e estilo antes de ativar. Gasta 1 chamada de cada modelo da cota do dia.
Depois, apague `P:\teste`.

### 4.3 (Opcional) Testar no PC Windows

Na pasta do projeto, com ffmpeg instalado no Windows:

```powershell
$env:GEMINI_API_KEY = "AIza..."
uv sync
uv run python scripts/testar_vozes.py --saida vozes
uv run python scripts/testar_abertura.py "P:\a postar\NOME DO CORTE.mp4" --saida teste --config P:\config.json --legenda P:\legenda.txt
```

---

## 5. Ativar, acompanhar e desligar

### 5.1 config.json

Nenhuma chave nova é obrigatória: sem elas, vale o padrão da tabela abaixo
(abertura **ligada**). Exemplo com tudo explícito:

```json
{
  "horarios_publicacao": ["18:00"],
  "plataformas_ativas": ["youtube"],
  "privacy_status_youtube": "public",
  "retencao_postados_dias": 7,
  "tiktok_direct_post_enabled": false,
  "tiktok_privacy_level": null,

  "abertura_ativa": true,
  "gemini_modelo": "gemini-3.8-flash",
  "gemini_modelo_reserva": "gemini-3.6-flash",
  "gemini_modelo_tts": "gemini-3.8-flash-tts",
  "tts_voz": "Fenrir",
  "tts_prompt_estilo": "locutor brasileiro de vídeo curto, empolgado e intrigante, ritmo rápido",
  "anexar_legenda_fixa": true,
  "duracao_maxima_segundos": 180,
  "ffmpeg_threads": 2,
  "fonte_texto": null,
  "video_encerramento": "/srv/publicador/muscultura-cta.mp4"
}
```

| Chave | Padrão | O que faz |
|---|---|---|
| `abertura_ativa` | `true` | `false` volta ao comportamento antigo (posta o corte puro). |
| `gemini_modelo` | `gemini-3.8-flash` | Modelo que assiste ao corte e escreve os textos. |
| `gemini_modelo_reserva` | `gemini-3.6-flash` | Usado nas 2 últimas das 5 tentativas, se o principal estiver sobrecarregado. `null` insiste só no principal. |
| `gemini_modelo_tts` | `gemini-3.8-flash-tts` | Modelo da narração. Também aceita os antigos `*-2.5-*-tts` (desligados pelo Google em 30/01/2027). |
| `tts_voz` | `Fenrir` | Voz pronta (seção 4.1). |
| `tts_prompt_estilo` | ver acima | Como a voz deve soar. Frase curta: estilo longo faz a voz variar. |
| `anexar_legenda_fixa` | `true` | Descrição = legenda gerada + `legenda.txt` embaixo (links, hashtags fixas). `false` usa só a gerada. |
| `duracao_maxima_segundos` | `180` | Limite do Shorts. Se abertura + corte + encerramento passar disso, o fim do corte é cortado (o encerramento fica inteiro). |
| `ffmpeg_threads` | `2` | Núcleos que o ffmpeg pode usar. Menos = mais lento, porém mais leve para o Home Assistant e o Jarvis. |
| `fonte_texto` | `null` | Caminho de outra fonte `.ttf`; `null` usa a Anton embutida. |
| `video_encerramento` | `/srv/publicador/muscultura-cta.mp4` | Vídeo colado no fim de todo corte. Ver [TUTORIAL_ENCERRAMENTO.md](TUTORIAL_ENCERRAMENTO.md). |

Como antes, o daemon relê o `config.json` a cada minuto, então mudar voz,
estilo ou ligar/desligar não exige reiniciar.

### 5.2 Ativar o código novo

O serviço em execução ainda roda o código **antigo** até ser reiniciado. Com a
chave no lugar e o ensaio (4.2) dando certo, reinicie fora do horário de
postagem (longe das 18:00):

```bash
sudo systemctl restart publicador.service
sudo systemctl status publicador.service
journalctl -u publicador.service -f
```

### 5.3 O que acontece às 18:00

1. Pega o vídeo mais antigo de "a postar".
2. Gemini: título, legenda, gancho, texto de tela, segundo do frame.
3. TTS: narração do gancho.
4. ffmpeg (baixa prioridade): frame parado com zoom crescendo + texto
   (estilo e leve rotação sorteados por dia) durante a narração, e depois o
   corte normal em 1080x1920.
5. Publica e move o original para `postados/`, junto com
   `NOME.mp4.json` (título, legenda, gancho, texto, segundo, estilo, voz).
   Quando a retenção apaga o vídeo, apaga o JSON junto. A retenção agora
   conta a partir do dia da postagem.

No `publicador.log` (P:) aparecem linhas como:

```
INFO publicador.conteudo: Gemini: título='...' gancho='...' texto='...' segundo=12.40
INFO publicador.conteudo: Narração gerada (Fenrir, 3.1s)
INFO publicador.conteudo: Abertura montada: estilo=amarelo_contorno rotação=-3.2° duração final=51.2s
```

### 5.4 Quando a IA falha

Em pico de demanda (`HTTP 503`, `HTTP 429` ou `Read timed out`), o daemon faz
até 5 tentativas, com esperas de 1, 2, 4 e 5 minutos; as duas últimas usam o
modelo reserva. Por isso a postagem pode atrasar uns 40 minutos num dia ruim.
O campo `modelo` do `.json` em `postados/` diz qual modelo respondeu.

Se faltar a chave, a cota acabar, o Gemini/TTS der erro ou o ffmpeg falhar, o
vídeo é publicado **sem abertura** (mas com o encerramento), com o título vindo do nome do arquivo
(sem os `_`) e a legenda de `legenda.txt`. O log mostra:

```
ERROR publicador.conteudo: Abertura com IA falhou para X.mp4, publicando sem abertura: ErroGemini: HTTP 429 RESOURCE_EXHAUSTED: ...
```

e o `.json` em `postados/` traz `"abertura": false` e o campo `"erro"`.

| Erro no log | Causa provável |
|---|---|
| `Chave da Gemini API não encontrada` | Falta `/opt/publicador/data/gemini_api_key.txt` ou o dono não é `publicador`. |
| `HTTP 400 INVALID_ARGUMENT: API key not valid` | Chave colada errada (espaço, linha a mais) ou apagada no AI Studio. |
| `HTTP 429 RESOURCE_EXHAUSTED` | Cota grátis do minuto/dia esgotada (seção 2). |
| `HTTP 403 PERMISSION_DENIED` | Modelo sem cota grátis para o projeto (ver o aviso do TTS na seção 2). |
| `HTTP 404 NOT_FOUND ... models/...` | Nome de modelo desativado; troque `gemini_modelo`/`gemini_modelo_tts` pelo atual da lista em <https://ai.google.dev/gemini-api/docs/models>. |
| `ffmpeg/ffprobe não instalados` | Rodar o passo 3.2. |

### 5.5 Desligar

Coloque `"abertura_ativa": false` no `config.json`. Vale a partir do próximo
minuto, sem reiniciar nada.

### 5.6 Consumo do servidor

Pensado para os 4 GB divididos com Home Assistant e Jarvis: sem SDK (só
`requests`), o vídeo vai ao Google lido do disco aos pedaços (nunca inteiro na
memória), e a montagem é um único ffmpeg com x264 `veryfast`, 2 threads e
`nice 15` (cede CPU para os outros serviços). No PC de testes, um corte de
30 s levou ~20 s para montar; no notebook, conte alguns minutos para cortes de
3 min, uma vez por dia. Os temporários ficam em `/opt/publicador/data/tmp` e
são apagados logo após a postagem.
