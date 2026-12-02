import type { FolderView, LocalDirWatchView } from "./api";

export function availableDirectoryFolders(folders: FolderView[], watches: LocalDirWatchView[]): FolderView[] {
  const watched = new Set(watches.map(item => item.folder_id));
  return folders.filter(item => !watched.has(item.id));
}
