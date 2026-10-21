import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import App from "./App";
import { AuthProvider } from "./auth";
import { ConfirmProvider, PromptProvider } from "./help";
import { I18nProvider, SimpleModeProvider } from "./i18n";
import "./styles.css";

const queryClient = new QueryClient();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <SimpleModeProvider>
          <I18nProvider>
            <ConfirmProvider>
              <PromptProvider>
                <AuthProvider>
                  <App />
                </AuthProvider>
              </PromptProvider>
            </ConfirmProvider>
          </I18nProvider>
        </SimpleModeProvider>
      </BrowserRouter>
    </QueryClientProvider>
  </StrictMode>,
);
