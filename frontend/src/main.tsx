import "@fontsource-variable/commissioner/index.css";
import "@fontsource-variable/pixelify-sans/index.css";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Navigate, Route, Routes } from "react-router";
import { Shell } from "./components/Shell";
import { connect } from "./live";
import { JobPage } from "./pages/JobPage";
import { LibrariesPage } from "./pages/LibrariesPage";
import { ProgressPage } from "./pages/ProgressPage";
import { QueuePage } from "./pages/QueuePage";
import "./styles.css";

void connect();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <BrowserRouter>
      <Routes>
        <Route element={<Shell />}>
          <Route index element={<LibrariesPage />} />
          <Route path="queue" element={<QueuePage />} />
          <Route path="progress" element={<ProgressPage />} />
          <Route path="jobs/:id" element={<JobPage />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Route>
      </Routes>
    </BrowserRouter>
  </StrictMode>,
);
