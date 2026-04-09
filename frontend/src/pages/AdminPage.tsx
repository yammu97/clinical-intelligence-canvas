import { useState, useEffect } from "react";
import {
  getRegistry,
  type RegistryResponse,
  type UploadResponse,
} from "../api/client";
import FileUpload from "../components/FileUpload";
import RegistryTable from "../components/RegistryTable";

export default function AdminPage() {
  const [registry, setRegistry] = useState<RegistryResponse | null>(null);
  const [successMsg, setSuccessMsg] = useState("");

  const loadRegistry = async () => {
    try {
      const data = await getRegistry();
      setRegistry(data);
    } catch {
      // Registry might not exist yet
    }
  };

  useEffect(() => {
    loadRegistry();
  }, []);

  const handleUploadSuccess = (data: UploadResponse) => {
    setSuccessMsg(
      `Uploaded: ${data.filename} → file_id: ${data.file_id}`
    );
    loadRegistry();
    setTimeout(() => setSuccessMsg(""), 5000);
  };

  return (
    <div className="page">
      <h1>Admin — Schema Management</h1>

      <section>
        <h2>Upload Schema</h2>
        <FileUpload onUploadSuccess={handleUploadSuccess} />
        {successMsg && <div className="success-banner">{successMsg}</div>}
      </section>

      <section>
        <h2>File Registry</h2>
        <button onClick={loadRegistry} className="refresh-btn">
          Refresh
        </button>
        <RegistryTable registry={registry} />
      </section>
    </div>
  );
}
