import { BrowserRouter, Routes, Route, NavLink } from "react-router-dom";
import AdminPage from "./pages/AdminPage";
import ChatPage from "./pages/ChatPage";
import DashboardListPage from "./pages/DashboardListPage";
import DashboardViewPage from "./pages/DashboardViewPage";
import TemplatePage from "./pages/TemplatePage";
import "./App.css";

function App() {
  return (
    <BrowserRouter>
      <nav className="top-nav">
        <span className="nav-brand">SDTM Chat Agent</span>
        <div className="nav-links">
          <NavLink to="/admin" className={({ isActive }) => isActive ? "active" : ""}>
            Admin
          </NavLink>
          <NavLink to="/chat" className={({ isActive }) => isActive ? "active" : ""}>
            Chat
          </NavLink>
          <NavLink to="/dashboards" className={({ isActive }) => isActive ? "active" : ""}>
            Dashboards
          </NavLink>
          <NavLink to="/templates" className={({ isActive }) => isActive ? "active" : ""}>
            Templates
          </NavLink>
        </div>
      </nav>
      <main>
        <Routes>
          <Route path="/admin" element={<AdminPage />} />
          <Route path="/chat" element={<ChatPage />} />
          <Route path="/dashboards" element={<DashboardListPage />} />
          <Route path="/dashboards/:id" element={<DashboardViewPage />} />
          <Route path="/templates" element={<TemplatePage />} />
          <Route path="*" element={<ChatPage />} />
        </Routes>
      </main>
    </BrowserRouter>
  );
}

export default App;
