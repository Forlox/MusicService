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
    return mutagen.File(file_path)

def tag_value(track, name, frame):
    if track.tags is None:
        return None
    value = track.tags.get(frame) if frame in track.tags else track.tags.get(name)
    if value is None:
        return None
    if hasattr(value, 'text'):
        value = value.text
    if isinstance(value, (list, tuple)):
        value = value[0] if value else None
    return str(value).strip() if value is not None else None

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
    if hasattr(ntpath, 'isreserved'):
        reserved = ntpath.isreserved(name)
    else:
        reserved = PureWindowsPath(name).is_reserved()
    if reserved:
        name = truncate_folder('_' + name, limit)
    return name

class FileManager:
    EXTENSIONS = ALLOWED_EXTENSIONS  # Нужно, не трогать
    def run(self):
        MUSIC_DIR.mkdir(parents=True, exist_ok=True)
        files = scan(MUSIC_DIR)
        logger.info(f"Сканирование папки MUSIC: найдено {len(files)} файлов")
        processed = 0
        for file in files:
            track = self.process(file)
            if track:
                processed += 1
                yield track
        logger.info(f"Обработано файлов: {processed}, ошибок: {len(files) - processed}")

    def process(self, file, organize=True, filename=None):
        try:
            return self._process(file, organize, filename)
        except (OSError, ValueError, mutagen.MutagenError) as e:
            logger.warning(f"Не удалось обработать файл {file}: {e}")
            return None

    def _process(self, file, organize=True, filename=None):
        filename = filename or file.name
        data = get_metadata(file)
        if data is None:
            logger.warning(f"Не удалось прочитать метаданные файла: {file}")
            return None

        author = normalize_author(tag_value(data, 'artist', 'TPE1') or 'Unknown') or 'Unknown'
        album = tag_value(data, 'album', 'TALB') or None
        title = tag_value(data, 'title', 'TIT2') or Path(filename).stem
        year = tag_value(data, 'date', 'TDRC') or None
        length = round(data.info.length)

        available = 259 - utf16_length(str(MUSIC_DIR.resolve())) - utf16_length(filename) - 2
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

        if organize:
            folder.mkdir(parents=True, exist_ok=True)

        new_path = folder / filename
        if not new_path.resolve().is_relative_to(MUSIC_DIR.resolve()):
            logger.warning(f"Путь выходит за пределы MUSIC: {new_path}")
            return
        if not organize:
            pass
        elif file != new_path and not new_path.exists():
            shutil.move(file, new_path)
            logger.debug(f"Файл перемещен: {file} -> {new_path}")
        elif file != new_path:  # не перезаписываем другой трек с тем же именем.
            new_path = file
            logger.debug(f"Файл оставлен на месте (уже существует): {file}")

        return {
            "title": title,
            "author": author,
            "album": album,
            "year": year,
            "length": length,
            "file_path": str(new_path)
        }
