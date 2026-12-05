import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { api, UnauthorizedError, type CookiesInfo, type Job, type NoteSummary } from "./api";

interface AppDataValue {
  jobs: Job[];
  notes: NoteSummary[];
  cookies: CookiesInfo | null;
  status: string;
  setStatus: (message: string) => void;
  refresh: () => Promise<void>;
}

const AppData = createContext<AppDataValue | null>(null);

export function useAppData(): AppDataValue {
  const value = useContext(AppData);
  if (!value) throw new Error("useAppData must be used inside AppDataProvider");
  return value;
}

const POLL_MS = 4000;

export function AppDataProvider({
  children,
  onUnauthorized,
}: {
  children: ReactNode;
  onUnauthorized: () => void;
}) {
  const [jobs, setJobs] = useState<Job[]>([]);
  const [notes, setNotes] = useState<NoteSummary[]>([]);
  const [cookies, setCookies] = useState<CookiesInfo | null>(null);
  const [status, setStatus] = useState("");
  const timer = useRef<number | undefined>(undefined);

  const refresh = useCallback(async () => {
    try {
      const [nextJobs, nextNotes, nextCookies] = await Promise.all([
        api<Job[]>("/jobs"),
        api<NoteSummary[]>("/notes"),
        api<CookiesInfo>("/api/cookies").catch(() => null),
      ]);
      setJobs(nextJobs);
      setNotes(nextNotes);
      setCookies(nextCookies);
    } catch (error) {
      if (error instanceof UnauthorizedError) onUnauthorized();
    }
  }, [onUnauthorized]);

  useEffect(() => {
    void refresh();
    timer.current = window.setInterval(() => void refresh(), POLL_MS);
    return () => window.clearInterval(timer.current);
  }, [refresh]);

  return (
    <AppData.Provider value={{ jobs, notes, cookies, status, setStatus, refresh }}>
      {children}
    </AppData.Provider>
  );
}
