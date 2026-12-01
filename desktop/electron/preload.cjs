const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('agentScribe', Object.freeze({
  platform: process.platform,
  initialAppearance: process.argv.includes('--agentscribe-appearance=dark') ? 'dark' : 'light',
  request: (method, params = {}) => ipcRenderer.invoke('desktop:request', { method, params }),
  subscribe: listener => {
    const handler = (_event, value) => listener(value);
    ipcRenderer.on('desktop:event', handler);
    return () => ipcRenderer.removeListener('desktop:event', handler);
  },
}));
