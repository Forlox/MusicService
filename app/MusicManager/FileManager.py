from pathlib import Path, PureWindowsPath
import mutagen, shutil, time
import logging
import ntpath
import re

logger = logging.getLogger(__name__)

ALLOWED_EXTENSIONS = {'.mp3', '.flac', '.wav'}
MUSIC_DIR = Path(__file__).resolve().parents[1] / "Music"

def scan(folder):
    files = []
    for file in Path(folder).rglob('*'):
        if (file.suffix.lower() in ALLOWED_EXTENSIONS and not file.is_symlink() and file.is_file()
                and file.resolve().is_relative_to(Path(folder).resolve())):
            files.append(file)
    return files

def get_metadata(file_path):
    track = mutagen.File(file_path, easy=True)
    if not track:
        return None
    return track

def normalize_author(author):
    separators = [',', ';', '&', ' feat.', ' feat ', 'ft.', ' ft ']
    for sep in separators:
        if sep in author:
            author = author.split(sep)[0]
    return author.strip()

def utf16_length(value):
    return len(value.encode('utf-16-le')) // 2

def truncate_folder(name, limit):
    return name.encode('utf-16-le')[:limit * 2].decode('utf-16-le', errors='ignore')

def safe_folder(name, limit=100):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', name).rstrip(' .')
    if not name or name in {'.', '..'}:
        name = 'Unknown'
    name = truncate_folder(name, limit).rstrip(' .') or '_'
    if ntpath.isreserved(name) if hasattr(ntpath, 'isreserved') else PureWindowsPath(name).is_reserved():
        name = truncate_folder('_' + name, limit)
    return name

class FileManager:
    EXTENSIONS = ALLOWED_EXTENSIONS  # Нужно, не трогать
    def __init__(self):
        self.tracks = []

    def run(self):
        MUSIC_DIR.mkdir(parents=True, exist_ok=True)
        files = scan(MUSIC_DIR)
        logger.info(f"Сканирование папки MUSIC: найдено {len(files)} файлов")
        for file in files:
            self.process(file)

    def process(self, file):
        data = get_metadata(file)

        if not data:
            logger.warning(f"Не удалось прочитать метаданные файла: {file}")
            return

        try:
            author = normalize_author(data["artist"][0])
        except KeyError:
            author = "Unknown"

        try:
            album = data["album"][0].strip()
        except KeyError:
            album = None

        available = 259 - utf16_length(str(MUSIC_DIR.resolve())) - utf16_length(file.name) - 2
        if album:
            available -= 1
            if available < 2:
                logger.warning(f"Слишком длинный путь к файлу: {file}")
                return
            author_limit = min(100, available // 2)
            album_limit = min(100, available - author_limit)
            folder = MUSIC_DIR / safe_folder(author, author_limit) / safe_folder(album, album_limit)
        else:
            if available < 1:
                logger.warning(f"Слишком длинный путь к файлу: {file}")
                return
            folder = MUSIC_DIR / safe_folder(author, min(100, available))

        if not folder.resolve().is_relative_to(MUSIC_DIR.resolve()):
            logger.warning(f"Путь выходит за пределы MUSIC: {folder}")
            return

        folder.mkdir(parents=True, exist_ok=True)

        new_path = folder / file.name
        if not new_path.resolve().is_relative_to(MUSIC_DIR.resolve()):
            logger.warning(f"Путь выходит за пределы MUSIC: {new_path}")
            return
        if file != new_path and not new_path.exists():
            shutil.move(file, new_path)
            logger.debug(f"Файл перемещен: {file} -> {new_path}")
        elif file != new_path:  # не перезаписываем другой трек с тем же именем.
            new_path = file
            logger.debug(f"Файл оставлен на месте (уже существует): {file}")

        self.tracks.append({
            "title": data.get("title", ["Unknown"])[0],
            "author": author,
            "album": album,
            "year": data.get("date", [None])[0],
            "length": round(data.info.length),
            "file_path": str(new_path)
        })
