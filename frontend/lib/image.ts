/**
 * Shrink a user-picked photo in the browser before upload: at most 256x256 px,
 * re-encoded as JPEG (which also drops EXIF metadata such as GPS location).
 * The API accepts profile photos up to 256 KB; this keeps phone-camera images
 * well under that.
 */
const MAX_SIDE = 256;
const MAX_BYTES = 240 * 1024;

export async function resizePhoto(file: File): Promise<string> {
  if (!/^image\/(png|jpeg|webp|gif|bmp)$/i.test(file.type)) {
    throw new Error("Please choose a PNG, JPEG, WebP, GIF or BMP image.");
  }
  if (file.size > 25 * 1024 * 1024) {
    throw new Error("That image is too large (max 25 MB).");
  }
  const url = URL.createObjectURL(file);
  try {
    const img = await new Promise<HTMLImageElement>((resolve, reject) => {
      const el = new Image();
      el.onload = () => resolve(el);
      el.onerror = () => reject(new Error("Could not read that image."));
      el.src = url;
    });
    const scale = Math.min(1, MAX_SIDE / Math.max(img.naturalWidth, img.naturalHeight));
    const w = Math.max(1, Math.round(img.naturalWidth * scale));
    const h = Math.max(1, Math.round(img.naturalHeight * scale));
    const canvas = document.createElement("canvas");
    canvas.width = w;
    canvas.height = h;
    const ctx = canvas.getContext("2d");
    if (!ctx) throw new Error("Could not process that image.");
    ctx.fillStyle = "#ffffff"; // transparent PNGs become white, not black, as JPEG
    ctx.fillRect(0, 0, w, h);
    ctx.drawImage(img, 0, 0, w, h);
    for (const quality of [0.85, 0.7, 0.5]) {
      const data = canvas.toDataURL("image/jpeg", quality);
      if (data.length * 0.75 <= MAX_BYTES) return data;
    }
    throw new Error("Could not make that image small enough.");
  } finally {
    URL.revokeObjectURL(url);
  }
}
