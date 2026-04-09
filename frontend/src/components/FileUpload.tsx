import { useState, useRef } from "react";
import { uploadSchema, type UploadResponse } from "../api/client";

interface FileUploadProps {
  onUploadSuccess: (data: UploadResponse) => void;
}

export default function FileUpload({ onUploadSuccess }: FileUploadProps) {
  const [accountId, setAccountId] = useState("");
  const [studyId, setStudyId] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const fileRef = useRef<HTMLInputElement>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError("");

    if (!accountId.trim()) {
      setError("Account ID is required");
      return;
    }
    if (!file) {
      setError("Please select a YAML file");
      return;
    }
    if (!file.name.endsWith(".yaml") && !file.name.endsWith(".yml")) {
      setError("Only .yaml or .yml files are accepted");
      return;
    }

    setLoading(true);
    try {
      const data = await uploadSchema(
        accountId.trim(),
        file,
        studyId.trim() || undefined
      );
      onUploadSuccess(data);
      setFile(null);
      if (fileRef.current) fileRef.current.value = "";
    } catch (err) {
      setError(err instanceof Error ? err.message : "Upload failed");
    } finally {
      setLoading(false);
    }
  };

  return (
    <form onSubmit={handleSubmit} className="upload-form">
      <div className="form-group">
        <label htmlFor="accountId">Account ID</label>
        <input
          id="accountId"
          type="text"
          value={accountId}
          onChange={(e) => setAccountId(e.target.value)}
          placeholder="e.g. pharma_corp"
        />
      </div>

      <div className="form-group">
        <label htmlFor="studyId">Study ID (optional)</label>
        <input
          id="studyId"
          type="text"
          value={studyId}
          onChange={(e) => setStudyId(e.target.value)}
          placeholder="e.g. STUDY_001"
        />
      </div>

      <div className="form-group">
        <label htmlFor="file">Schema File (.yaml)</label>
        <input
          id="file"
          ref={fileRef}
          type="file"
          accept=".yaml,.yml"
          onChange={(e) => setFile(e.target.files?.[0] || null)}
        />
      </div>

      {error && <div className="error-banner">{error}</div>}

      <button type="submit" disabled={loading}>
        {loading ? "Uploading..." : "Upload Schema"}
      </button>
    </form>
  );
}
