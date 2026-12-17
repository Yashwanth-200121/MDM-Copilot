import React from "react";
import ReactDOM from "react-dom/client";
import "./styles.css";
import "./themes.css";
import App from "./App";
import { applyTheme, loadTheme } from "./lib/theme";

// before first paint, so a saved theme never flashes the default one
applyTheme(loadTheme());

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
