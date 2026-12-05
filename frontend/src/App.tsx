import { useEffect, useState, type FormEvent } from "react";
import { Link, Route, Routes } from "react-router-dom";
import { AppDataProvider } from "./lib/store";
import { Layout } from "./components/Layout";
import { Overview } from "./pages/Overview";
import { Reels } from "./pages/Reels";
import { ReelDetail } from "./pages/ReelDetail";
import { Processing } from "./pages/Processing";
import { Notes } from "./pages/Notes";
import { NoteDetail } from "./pages/NoteDetail";
import { Upload } from "./pages/Upload";
import { Graph } from "./pages/Graph";

function NotFound() {
  return (
    <div className="flex flex-col gap-2">
      <h1 className="text-2xl font-medium text-zinc-100">Page not found</h1>
      <p className="text-sm text-zinc-500">
        That route doesn't exist. <Link to="/" className="text-amber-300">Back to overview</Link>
      </p>
    </div>
  );
}

export default function App() {
  const [authState, setAuthState] = useState<"checking" | "signedOut" | "signedIn">("checking");
  const [authEnabled, setAuthEnabled] = useState(false);
  const [authError, setAuthError] = useState("");
  const [authPending, setAuthPending] = useState(false);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");

  useEffect(() => {
    let active = true;
    fetch("/api/auth/status")
      .then(async (res) => {
        if (!res.ok) throw new Error(`Authentication check failed (${res.status})`);
        return res.json();
      })
      .then((status: { enabled: boolean; authenticated: boolean }) => {
        if (active) {
          setAuthEnabled(status.enabled);
          setAuthState(!status.enabled || status.authenticated ? "signedIn" : "signedOut");
        }
      })
      .catch(() => {
        if (active) {
          setAuthError("We couldn't reach the sign-in service. Check your connection and try again.");
          setAuthState("signedOut");
        }
      });
    return () => {
      active = false;
    };
  }, []);

  async function handleLogin(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setAuthError("");
    setAuthPending(true);
    try {
      const res = await fetch("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username, password }),
      });
      if (!res.ok) {
        setAuthError(
          res.status === 401
            ? "That username and password don't match."
            : "Sign-in failed. Please try again."
        );
        return;
      }
      setPassword("");
      setAuthEnabled(true);
      setAuthState("signedIn");
    } catch {
      setAuthError("We couldn't reach the sign-in service. Check your connection and try again.");
    } finally {
      setAuthPending(false);
    }
  }

  async function handleLogout() {
    try {
      const res = await fetch("/api/auth/logout", { method: "POST" });
      if (!res.ok) throw new Error(`Sign-out failed (${res.status})`);
      setPassword("");
      setAuthState("signedOut");
      setAuthError("");
    } catch {
      setAuthError("Sign out failed. Please check your connection and try again.");
    }
  }

  if (authState !== "signedIn") {
    return (
      <main className="signin-screen">
        <div className="signin-grain" aria-hidden="true" />
        <section className="signin-card" aria-labelledby="signin-heading">
          <a className="signin-wordmark" href="/" aria-label="reel2notes home">
            reel<span>2</span>notes<span className="wordmark-period">.</span>
          </a>
          <div className="signin-visual" aria-hidden="true">
            <div className="film-frame">
              <span className="film-frame-index">FRAME 001 / 008</span>
              <span className="film-frame-mark">
                R<span>2</span>N
              </span>
              <span className="film-frame-caption">
                A library for what
                <br />
                caught your eye.
              </span>
              <div className="film-orbit film-orbit-one" />
              <div className="film-orbit film-orbit-two" />
              <div className="film-spark" />
            </div>
            <div className="film-caption-row">
              <span>CAPTURE</span>
              <i />
              <span>UNDERSTAND</span>
              <i />
              <span>REMEMBER</span>
            </div>
          </div>
          <div className="signin-copy">
            <p className="eyebrow">
              <span className="status-dot" /> PRIVATE STUDY SPACE
            </p>
            <h1 id="signin-heading">
              Keep the ideas
              <br />
              that <em>stay with you.</em>
            </h1>
            <p className="signin-intro">Sign in to pick up where your curiosity left off.</p>
          </div>
          {authState === "checking" ? (
            <div className="signin-loading" role="status">
              Checking your session<span className="loading-dots">...</span>
            </div>
          ) : (
            <form className="signin-form" onSubmit={handleLogin}>
              <label htmlFor="signin-username">Username</label>
              <input
                autoComplete="username"
                autoFocus
                id="signin-username"
                maxLength={256}
                onChange={(event) => setUsername(event.target.value)}
                required
                value={username}
              />
              <label htmlFor="signin-password">Password</label>
              <input
                autoComplete="current-password"
                id="signin-password"
                maxLength={256}
                onChange={(event) => setPassword(event.target.value)}
                required
                type="password"
                value={password}
              />
              {authError && (
                <p className="signin-error" role="alert">
                  {authError}
                </p>
              )}
              <button className="signin-submit" disabled={authPending} type="submit">
                <span>{authPending ? "Opening your library" : "Enter your library"}</span>
                <span aria-hidden="true">{authPending ? "…" : "↗"}</span>
              </button>
            </form>
          )}
          <footer className="signin-footer">
            <span>NO FEED. JUST WHAT YOU CHOOSE TO KEEP.</span>
            <span>
              REEL2NOTES <i>©</i> 2026
            </span>
          </footer>
        </section>
      </main>
    );
  }

  return (
    <AppDataProvider onUnauthorized={() => setAuthState("signedOut")}>
      <Routes>
        <Route element={<Layout authEnabled={authEnabled} onLogout={handleLogout} />}>
          <Route index element={<Overview />} />
          <Route path="reels" element={<Reels />} />
          <Route path="reels/:sha" element={<ReelDetail />} />
          <Route path="processing" element={<Processing />} />
          <Route path="library" element={<Notes />} />
          <Route path="library/:slug" element={<NoteDetail />} />
          <Route path="graph" element={<Graph />} />
          <Route path="add" element={<Upload />} />
          <Route path="*" element={<NotFound />} />
        </Route>
      </Routes>
    </AppDataProvider>
  );
}
