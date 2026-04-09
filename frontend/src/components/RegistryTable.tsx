import type { RegistryResponse } from "../api/client";

interface RegistryTableProps {
  registry: RegistryResponse | null;
}

export default function RegistryTable({ registry }: RegistryTableProps) {
  if (!registry || Object.keys(registry.accounts).length === 0) {
    return <p className="empty-state">No schemas registered yet.</p>;
  }

  const rows: {
    accountId: string;
    studyId: string;
    fileId: string;
    filename: string;
    uploadedAt: string;
  }[] = [];

  for (const [accountId, account] of Object.entries(registry.accounts)) {
    if (account.file_id) {
      rows.push({
        accountId,
        studyId: "—",
        fileId: account.file_id,
        filename: account.filename,
        uploadedAt: account.uploaded_at,
      });
    }
    for (const [studyId, study] of Object.entries(account.studies || {})) {
      rows.push({
        accountId,
        studyId,
        fileId: study.file_id,
        filename: study.filename,
        uploadedAt: study.uploaded_at,
      });
    }
  }

  return (
    <table className="registry-table">
      <thead>
        <tr>
          <th>Account</th>
          <th>Study</th>
          <th>File ID</th>
          <th>Filename</th>
          <th>Uploaded</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((row, i) => (
          <tr key={i}>
            <td>{row.accountId}</td>
            <td>{row.studyId}</td>
            <td className="mono">{row.fileId.slice(0, 20)}...</td>
            <td>{row.filename}</td>
            <td>{new Date(row.uploadedAt).toLocaleString()}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
