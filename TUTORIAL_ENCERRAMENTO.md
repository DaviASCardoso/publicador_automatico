# Encerramento: pedido de inscrição no fim de todo corte

Na hora da postagem o daemon tira a tela final do Vizard (se houver) e cola o
vídeo de inscrição depois do corte, com ou sem a abertura com IA.

**Não precisa de pacote nem credencial nova**: usa o mesmo ffmpeg da abertura.

## 1. Configurar

No `config.json` (`P:\config.json`):

```json
"video_encerramento": "/srv/publicador/muscultura-cta.mp4"
```

- O caminho é o do **servidor**, não o `P:\`. Só o nome (`"outro.mp4"`) também
  funciona e vale a partir da pasta compartilhada.
- Sem a chave, vale o caminho acima.
- `null` desliga o encerramento e também a remoção da tela do Vizard.
- O config e o vídeo são lidos de novo a cada postagem: dá para trocar os dois
  sem reiniciar o serviço.
- O vídeo pode ter qualquer resolução, fps ou áudio (até sem áudio): é
  convertido para 1080x1920 no fps do corte. Máximo de 30 s.

## 2. Atualizar o servidor

Fora do horário das 18:00. No PC:

```powershell
cd D:\postador_automatico_cortes
git switch main
git merge --ff-only encerramento-inscricao
git push
```

No servidor (`ssh davi@192.168.0.103`):

```bash
cd /opt/publicador/app
sudo -u publicador git pull
sudo -u publicador uv sync

# ensaio: não publica nem mexe na fila; resultado em P:\teste
sudo -u publicador .venv/bin/python scripts/testar_encerramento.py \
    "/srv/publicador/a postar/Como nosso conteúdo salvou uma vida.mp4" \
    --saida /srv/publicador/teste
```

Se terminar em `OK` e o vídeo estiver bom, ative:

```bash
sudo systemctl restart publicador.service
sudo systemctl status publicador.service
```

Para voltar atrás sem mexer no código: `"video_encerramento": null`.

## 3. Como a tela do Vizard é reconhecida

Pela imagem, não pelos metadados: se o último quadro é escuro (YAVG abaixo de
30), o corte termina no primeiro quadro desse trecho escuro final. O som do
logo começa até 25 ms antes da tela, então o áudio do corte para 40 ms antes
dela e o resto é silêncio. Cortes do Opus terminam em cena normal e ficam
inteiros. Se os últimos 10 s forem todos escuros, nada é cortado (e o log
avisa).

## 4. Quando algo falha

O vídeo é postado sem o encerramento. O log traz a linha `ERROR` e o `.json`
em `postados/` traz `"encerramento": false` e o motivo em `erro_encerramento`.

| Erro no log | Causa |
|---|---|
| `Vídeo de encerramento não encontrado` | Caminho errado no config ou arquivo apagado. |
| `Encerramento incompleto ou corrompido` | Arquivo ainda sendo copiado ou estragado; copie de novo. |
| `Encerramento de Ns é longo demais` | Passa de 30 s. |
| `Falha ao juntar o encerramento` | Erro do ffmpeg na montagem; o detalhe vem na mesma linha. |

Mesmo sem o encerramento, a tela do Vizard continua sendo removida; só se a
própria montagem falhar é que o arquivo original vai como está.
