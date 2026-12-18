"""Generate bounded previews from known archive paths, without writing media."""
from io import BytesIO
from pathlib import Path
import subprocess
from threading import BoundedSemaphore


LIMIT = BoundedSemaphore(2)
STILL = {'.jpg','.jpeg','.png','.heic','.heif','.gif','.bmp','.tif','.tiff','.webp'}
VIDEO = {'.mov','.mp4','.mpg','.mpeg','.avi','.mts','.m2ts','.3gp','.m4v','.mkv'}


def preview(root, relative):
    if root is None:
        raise FileNotFoundError('Kein Medienordner')
    root = Path(root).resolve(strict=True)
    target = (root / relative).resolve(strict=True)
    if not target.is_relative_to(root) or not target.is_file():
        raise FileNotFoundError('Datei nicht verfügbar')
    with LIMIT:
        if target.suffix.lower() in STILL:
            try:
                from PIL import Image, ImageOps
                if target.suffix.lower() in {'.heic','.heif'}:
                    import pillow_heif
                    pillow_heif.register_heif_opener()
                with Image.open(target) as source:
                    image = ImageOps.exif_transpose(source)
                    image.thumbnail((720,480))
                    output = BytesIO()
                    image.convert('RGB').save(output,format='JPEG',quality=83)
                    return output.getvalue()
            except (OSError, ImportError, ValueError):
                pass
        if target.suffix.lower() in STILL | VIDEO:
            result = subprocess.run(['ffmpeg','-nostdin','-v','error','-i',str(target),
                '-frames:v','1','-vf','scale=720:480:force_original_aspect_ratio=decrease',
                '-f','image2pipe','-vcodec','mjpeg','pipe:1'], capture_output=True, timeout=15)
            if result.returncode==0 and result.stdout:
                return result.stdout
        raise ValueError('Vorschau nicht verfügbar')
