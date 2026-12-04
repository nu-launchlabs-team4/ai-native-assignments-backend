import pymupdf

from app.ai.file_images import MAX_SIDE_PX, render


def pdf(pages: int) -> bytes:
    document = pymupdf.open()
    for number in range(pages):
        document.new_page().insert_text((72, 72), f"Working, page {number + 1}")
    return document.tobytes()


def png(width: int, height: int) -> bytes:
    return pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, width, height), False).tobytes("png")


def size(data: bytes) -> tuple[int, int]:
    pixmap = pymupdf.Pixmap(data)
    return pixmap.width, pixmap.height


def test_a_pdf_becomes_one_picture_per_page_up_to_the_limit() -> None:
    images = render(pdf(3), max_pages=2)

    assert len(images) == 2
    assert all(image.media_type == "image/png" for image in images)
    assert max(size(images[0].data)) <= MAX_SIDE_PX


def test_a_large_photo_is_scaled_down() -> None:
    [image] = render(png(4000, 3000), max_pages=4)

    assert max(size(image.data)) <= MAX_SIDE_PX


def test_files_that_are_not_pdf_png_or_jpeg_or_are_broken_give_no_pictures() -> None:
    assert render(b"GIF89a....", max_pages=4) == []
    assert render(b"%PDF-1.7\nnot really a pdf", max_pages=4) == []
