# Integração inicial com o painel Android

Este pacote adiciona uma ponte de rede local ao Jarvis para Windows e um gateway independente
para rodar no Termux. A interface do painel não é alterada por estes arquivos.

## 1. Ponte no Windows

A ponte chama o `TextAssistant` original e o mesmo `ToolRegistry` do projeto. Ela não cria
uma API para executar comandos arbitrários. A rota de permissões aceita somente o modelo fechado
validado pelo Jarvis; clientes Android antigos que enviam cinco chaves continuam compatíveis, e
a nova permissão de casa inteligente permanece desligada nesses envios. As ferramentas continuam
sujeitas às permissões salvas na engrenagem do Jarvis; exclusões continuam usando a confirmação
do Windows.

Instale as dependências e o projeto no Windows, na pasta extraída:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e .
```

Abra o Jarvis uma vez com `jarvis` e conclua a configuração da chave Gemini. Depois feche o orb
e inicie a ponte:

```powershell
jarvis --modo ponte
```

Na primeira execução, a ponte cria um token aleatório e o salva em:

`%APPDATA%\Jarvis\bridge_token.txt`

O token também aparece uma vez no terminal na primeira inicialização. Copie-o diretamente para
o arquivo local do Termux. Não cole o token nem o Access Secret da Tuya em chats, prints ou no
código público.

A ponte escuta na porta TCP 8765. Para permitir somente conexões da rede local, abra o
PowerShell como Administrador e execute:

```powershell
New-NetFirewallRule -DisplayName "JARVIS Bridge - Private LAN" -Direction Inbound -Action Allow -Protocol TCP -LocalPort 8765 -Profile Private -RemoteAddress LocalSubnet
```

O Windows deve estar conectado a uma rede marcada como **Privada**. Não crie redirecionamento
de porta no roteador e não exponha a porta 8765 à internet. Use apenas uma rede Wi-Fi/Ethernet
confiável, com senha.

Para conferir o IP/MAC Ethernet do PC, use no PowerShell:

```powershell
Get-NetAdapter -Physical | Format-Table Name, Status, MacAddress
ipconfig
```

A ponte imprime os endereços IPv4 LAN detectados ao iniciar. O MAC mostrado em `Get-NetAdapter`
será usado na configuração Wake-on-LAN do Termux.

Rotas da ponte Windows:

- `GET /health` — teste simples sem dados privados.
- `GET /api/status` — exige `Authorization: Bearer <token>`.
- `GET /api/permissions` e `POST /api/permissions` — consultam/alteram as permissões; o servidor valida o conjunto completo e o ToolRegistry passa a usar os novos valores imediatamente.
- `POST /api/chat` — recebe `{"message":"..."}`.
- `GET /api/commands/next`, `POST /api/commands` e `POST /api/commands/result` — fila interna autenticada para comandos de luz; aceita somente `on` e `off`.

A origem web padrão permitida é `http://127.0.0.1:8080` e `http://localhost:8080`. Se o painel
usar outra origem local, configure `JARVIS_BRIDGE_ALLOWED_ORIGINS` no ambiente do Windows com
a origem exata, separada por vírgula.

## 2. Gateway independente no Termux

Copie `android_support/termux_gateway.py` e `android_support/jarvis_gateway.example.json` para
uma pasta no celular, por exemplo `~/central/`. Renomeie a cópia de exemplo para
`jarvis_gateway.json` e preencha localmente:

- `pc_bridge_url`: endereço LAN do PC impresso ao iniciar a ponte, por exemplo
  `http://192.168.1.50:8765`.
- `pc_bridge_token`: token gerado pela ponte Windows.
- `wake_on_lan.mac`: MAC da placa Ethernet do PC.
- `wake_on_lan.broadcast`: broadcast da rede local, normalmente `192.168.0.255` ou
  `192.168.1.255`; confirme pela rede do roteador.
- `tuya.client_id` e `tuya.client_secret`: Access ID e Access Secret do projeto Tuya.
- `tuya.device_id`: ID do dispositivo Smart Life já vinculado.
- `tuya.endpoint`: endpoint correspondente ao Data Center do projeto Tuya.

Restrinja o arquivo de configuração no Termux:

```bash
chmod 600 ~/central/jarvis_gateway.json
```

Inicie o gateway em uma segunda sessão do Termux, sem parar o servidor atual do painel:

```bash
python ~/central/termux_gateway.py
```

Ele escuta somente em `127.0.0.1:8081`, portanto não fica aberto para a rede Wi-Fi. O gateway
tem estas rotas para o painel:

- `GET /health`
- `GET /api/status`
- `GET /api/light`
- `GET /api/permissions` e `POST /api/permissions` (encaminhadas ao PC, exigem que ele esteja online)
- `POST /api/light` com `{"action":"on"}` ou `{"action":"off"}`
- `POST /api/wake` com `{}`
- `POST /api/chat` com `{"message":"..."}`

O gateway mantém as rotas `/api/light` usadas pelos botões atuais sem alterá-las. Quando
`tuya`, `pc_bridge_url` e `pc_bridge_token` estão configurados, ele também inicia um worker em
segundo plano que consulta a fila autenticada do PC, executa somente ligar/desligar pela Tuya e
devolve o resultado. Não é necessário abrir outra porta no celular: o Termux inicia a conexão
com o PC, e o gateway continua escutando somente em `127.0.0.1:8081`.

Para controlar a luz pela voz:

1. Mantenha `jarvis --modo ponte` aberto em um terminal do Windows.
2. Abra o JARVIS normal (`jarvis`) em outro terminal para usar a janela e o microfone.
3. Mantenha o gateway do Termux aberto no celular, com os três campos de conexão preenchidos.
4. Na engrenagem do JARVIS no PC, entre em **Permissões** e ative **Casa inteligente**.
5. Fale "Jarvis, ligue a luz" ou "Jarvis, desligue a luz".

A permissão **Casa inteligente** começa desligada e não libera nenhuma outra ferramenta. Se o
celular ou a ponte estiverem indisponíveis, o JARVIS informa que não conseguiu confirmar a ação.
Os botões atuais do painel continuam usando `/api/light` diretamente no Termux.

## 3. Wake-on-LAN no Windows

Além do MAC Ethernet, o recurso depende de suporte da placa de rede e da BIOS/UEFI. Ative
Wake-on-LAN / Power on by PCI-E / Resume by LAN na BIOS, e nas propriedades avançadas da placa
Ethernet do Windows habilite Wake on Magic Packet e permita que o dispositivo acorde o PC.
O gateway do Termux envia o pacote mágico pela rede local. Wake-on-LAN por Wi-Fi não é suportado
por muitas placas; prefira conexão Ethernet no PC.

## 4. Tuya / Smart Life

O gateway usa Cloud Authorization: obtém um token, consulta as funções suportadas pelo dispositivo
e escolhe um comando Booleano de interruptor antes de enviar ON/OFF. Isso evita assumir que todo
interruptor use o mesmo código. As credenciais ficam no arquivo local do Termux e não são enviadas
para o PC nem para o navegador.

Escolha o endpoint pelo Data Center exibido em Overview no projeto Tuya. Eastern America usa
`https://openapi-ueaz.tuyaus.com`; Western America usa `https://openapi.tuyaus.com`. O exemplo
inclui o endpoint Eastern America porque foi esse o Data Center registrado durante a configuração
anterior; confirme se o projeto atual continua nele.
