import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App.jsx";
import MailApp from "./MailApp.jsx";
import "./index.css";

const isMailPath = window.location.pathname.replace(/\/+$/, "") === "/mail";

createRoot(document.getElementById("root")).render(
  <StrictMode>
    {isMailPath ? <MailApp /> : <App />}
  </StrictMode>
);
