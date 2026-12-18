import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { Layout } from "./components/Layout";
import { ToastProvider } from "./components/Toast";
import "./index.css";
import { Home } from "./pages/Home";
import { Incidents } from "./pages/Incidents";
import { InvestigationWorkspace } from "./pages/Investigation";
import { Overview } from "./pages/Overview";
import { ReportPage } from "./pages/Report";
import { Scenarios } from "./pages/Scenarios";
import { Services } from "./pages/Services";
import { Settings } from "./pages/Settings";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <ToastProvider>
      <BrowserRouter>
        <Routes>
          <Route index element={<Home />} />
          <Route element={<Layout />}>
            <Route path="overview" element={<Overview />} />
            <Route path="services" element={<Services />} />
            <Route path="incidents" element={<Incidents />} />
            <Route path="incidents/:incidentId/investigation" element={<InvestigationWorkspace />} />
            <Route path="incidents/:incidentId/report" element={<ReportPage />} />
            <Route path="scenarios" element={<Scenarios />} />
            <Route path="settings" element={<Settings />} />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Route>
        </Routes>
      </BrowserRouter>
    </ToastProvider>
  </StrictMode>,
);
