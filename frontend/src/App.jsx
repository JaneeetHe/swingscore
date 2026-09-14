import { Link, Navigate, Route, Routes } from "react-router-dom";

import Upload from "./pages/Upload.jsx";
import Progress from "./pages/Progress.jsx";
import Report from "./pages/Report.jsx";

export default function App() {
  return (
    <div className="shell">
      <header className="masthead">
        <Link to="/" className="masthead__name">
          SwingScore
        </Link>
        <span className="masthead__what">
          Tennis forehand, measured against a reference stroke
        </span>
      </header>

      <main>
        <Routes>
          <Route path="/" element={<Upload />} />
          <Route path="/progress/:taskId" element={<Progress />} />
          <Route path="/report/:taskId" element={<Report />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </main>
    </div>
  );
}
