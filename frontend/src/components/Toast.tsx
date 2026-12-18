import { CheckCircle2, AlertTriangle, Info, X } from "lucide-react";
import { createContext, useCallback, useContext, useState, type ReactNode } from "react";

type Kind = "success" | "error" | "info";
interface ToastItem {
  id: number;
  kind: Kind;
  text: string;
}
const Ctx = createContext<(kind: Kind, text: string) => void>(() => {});

export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<ToastItem[]>([]);
  const push = useCallback((kind: Kind, text: string) => {
    const id = Date.now() + Math.random();
    setItems((prev) => [...prev.slice(-3), { id, kind, text }]);
    window.setTimeout(() => setItems((prev) => prev.filter((t) => t.id !== id)), kind === "error" ? 8000 : 4000);
  }, []);
  const icon = { success: CheckCircle2, error: AlertTriangle, info: Info };
  const color = { success: "text-ok", error: "text-crit", info: "text-info" };
  return (
    <Ctx.Provider value={push}>
      {children}
      <div className="fixed bottom-4 right-4 z-50 flex w-96 max-w-[calc(100vw-2rem)] flex-col gap-2">
        {items.map((t) => {
          const Icon = icon[t.kind];
          return (
            <div key={t.id} className="flex items-start gap-2 rounded-md border border-line bg-surface-2 px-3 py-2.5 shadow-xl">
              <Icon size={15} className={`mt-0.5 shrink-0 ${color[t.kind]}`} />
              <div className="flex-1 text-ink-1">{t.text}</div>
              <button className="text-ink-3 hover:text-ink-1" onClick={() => setItems((p) => p.filter((x) => x.id !== t.id))}>
                <X size={14} />
              </button>
            </div>
          );
        })}
      </div>
    </Ctx.Provider>
  );
}

export const useToast = () => useContext(Ctx);
