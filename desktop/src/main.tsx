import { createRoot } from 'react-dom/client';
import { App } from './App';
import { Overlay } from './Overlay';
import { ComponentLab } from './ComponentLab';
import { KnowledgeWindow } from './Knowledge';
import { bridge, type Material } from './types';
import './style.css';
import 'virtual:qt-theme.css';

const surface = document.documentElement;
surface.dataset.platform = bridge?.platform || '';
surface.dataset.theme = bridge?.initialAppearance || 'light';
function render() {
  createRoot(document.getElementById('root')!).render(location.hash === '#knowledge' ? <KnowledgeWindow /> : location.hash === '#overlay' ? <Overlay /> : location.hash === '#components' ? <ComponentLab /> : <App />);
}
function applyMaterial(value: Material | null) {
  surface.dataset.materialTheme = value?.appearance || '';
  if (!value) return;
  surface.style.setProperty('--wallpaper-image', `url("${value.image}")`);
  surface.style.setProperty('--wallpaper-size', `${value.width}px ${value.height}px`);
  surface.style.setProperty('--wallpaper-position', `${value.x}px ${value.y}px`);
}
if (location.hash === '#overlay' || location.hash === '#components' || !bridge) {
  render();
} else {
  surface.classList.add('glass-window');
  // Install once per document, before either the startup page or the course window paints.
  let receivedEvent = false;
  bridge.subscribe(({ event, data }) => {
    if (event === 'material') { receivedEvent = true; applyMaterial(data); }
  });
  const initial = bridge.request('material.get').then(value => {
    if (!receivedEvent) applyMaterial(value);
  }).catch(() => {});
  // A slow or unavailable OS thumbnail must not hold up the recording UI.
  void Promise.race([initial, new Promise(resolve => setTimeout(resolve, 120))]).then(render);
}
