import { useCallback, useEffect, useState } from "react";

import Chat from "./Chat";
import Inbox from "./Inbox";
import type { LavenderEvent } from "./api";
import { EventStream } from "./events";
import "./App.css";

type View = "chat" | "inbox";

function App() {
  const [view, setView] = useState<View>("chat");
  const [events, setEvents] = useState<LavenderEvent[]>([]);
  const [seq, setSeq] = useState(0);
  const [activeTask, setActiveTask] = useState<string | null>(null);

  useEffect(() => {
    const stream = new EventStream();
    const dispose = stream.on((event) => {
      setEvents((current) => [...current, event]);
      setSeq((value) => value + 1);
    });
    void stream.start();
    return () => {
      dispose();
      stream.close();
    };
  }, []);

  const openTask = useCallback((taskId: string) => {
    setActiveTask(taskId);
    setView("inbox");
  }, []);

  return (
    <div className="app">
      <aside className="sidebar">
        <h1 className="brand">Lavender</h1>
        <button
          type="button"
          className={view === "chat" ? "tab active" : "tab"}
          onClick={() => setView("chat")}
        >
          Chat
        </button>
        <button
          type="button"
          className={view === "inbox" ? "tab active" : "tab"}
          onClick={() => setView("inbox")}
        >
          Inbox
        </button>
      </aside>
      <main className="content">
        {view === "chat"
          ? <Chat events={events} onOpenTask={openTask} />
          : <Inbox seq={seq} activeTask={activeTask} onSelect={setActiveTask} />}
      </main>
    </div>
  );
}

export default App;
