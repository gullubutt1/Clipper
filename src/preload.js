const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('api', {
  getState: () => ipcRenderer.invoke('state:get'),
  runSetup: () => ipcRenderer.invoke('setup:run'),
  openSetupLog: () => ipcRenderer.invoke('setup:log'),
  saveSettings: (s) => ipcRenderer.invoke('settings:save', s),
  chooseFolder: () => ipcRenderer.invoke('folder:choose'),
  openFolder: () => ipcRenderer.invoke('folder:open'),
  showFile: (f) => ipcRenderer.invoke('file:show', f),
  openPath: (p) => ipcRenderer.invoke('path:open', p),
  addJobs: (urls) => ipcRenderer.invoke('jobs:add', urls),
  stopJobs: () => ipcRenderer.invoke('jobs:stop'),
  submitReview: (id, reply) => ipcRenderer.invoke('jobs:review', id, reply),
  copyText: (t) => ipcRenderer.invoke('clipboard:write', t),
  openClaude: () => ipcRenderer.invoke('claude:open'),
  clearJobs: () => ipcRenderer.invoke('jobs:clear'),
  onSetupProgress: (cb) => ipcRenderer.on('setup:progress', (_e, d) => cb(d)),
  onJobUpdate: (cb) => ipcRenderer.on('job:update', (_e, d) => cb(d)),
});
