// Entry point of the browser demo (demo.html): the real app, with the fake backend installed first.
import './install.ts';
import React from 'react';
import ReactDOM from 'react-dom/client';
import { AuthProvider } from '../context/AuthContext.tsx';
import { App } from '../App.tsx';
import { DemoBanner } from './DemoBanner.tsx';
import '../index.css';
import { preventIosFocusZoom } from '../utils/iosViewport.ts';
import { hideFocusAfterPointerModifiers } from '../utils/pointerFocus.ts';
import { startTheme } from '../utils/theme.ts';

// The same page-wide fixes main.tsx starts (an iPhone would otherwise zoom in on every text field)
preventIosFocusZoom();
hideFocusAfterPointerModifiers();
startTheme();

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <AuthProvider>
      <App />
    </AuthProvider>
    <DemoBanner />
  </React.StrictMode>
);
