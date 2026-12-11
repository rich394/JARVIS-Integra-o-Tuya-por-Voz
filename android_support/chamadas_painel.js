// Exemplos para conectar os controles EXISTENTES do painel ao gateway no Termux.
// O script nao desenha componentes nem altera o layout; so fornece funcoes de rede.
const JARVIS_GATEWAY = 'http://127.0.0.1:8081';

async function jarvisGateway(path, options = {}) {
  const response = await fetch(`${JARVIS_GATEWAY}${path}`, {
    ...options,
    headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || `Gateway HTTP ${response.status}`);
  return data;
}

// No clique de ligar/desligar do widget da luz:
async function jarvisDefinirLuz(ligada) {
  return jarvisGateway('/api/light', {
    method: 'POST',
    body: JSON.stringify({ action: ligada ? 'on' : 'off' }),
  });
}

// Para atualizar o selo/estado da luz:
async function jarvisLerLuz() {
  return jarvisGateway('/api/light');
}

// No botao de ligar o computador:
async function jarvisAcordarPC() {
  return jarvisGateway('/api/wake', {
    method: 'POST',
    body: JSON.stringify({}),
  });
}

// Para enviar texto ao JARVIS que roda no Windows:
async function jarvisEnviarMensagem(texto) {
  return jarvisGateway('/api/chat', {
    method: 'POST',
    body: JSON.stringify({ message: texto }),
  });
}

// Estado do PC / assistente:
async function jarvisEstadoPC() {
  return jarvisGateway('/api/status');
}

// Para a engrenagem do painel Android (o servidor valida todas as chaves/valores):
async function jarvisLerPermissoes() {
  return jarvisGateway('/api/permissions');
}

async function jarvisSalvarPermissoes(permissions) {
  return jarvisGateway('/api/permissions', {
    method: 'POST',
    body: JSON.stringify({ permissions }),
  });
}
