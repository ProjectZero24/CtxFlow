import { AppProvider } from "./store/AppContext";
import { AppShell } from "./shell/AppShell";
import { useInit } from "./hooks/useInit";

function Inner() {
  useInit();
  return <AppShell />;
}

export default function App() {
  return (
    <AppProvider>
      <Inner />
    </AppProvider>
  );
}
