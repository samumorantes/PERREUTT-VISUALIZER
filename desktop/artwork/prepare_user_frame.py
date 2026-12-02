"""Convert the owner's transparent artwork to PNG without changing its pixels."""
from pathlib import Path
from PySide6.QtGui import QImage

HERE = Path(__file__).resolve().parent

def main():
    frame = QImage(str(HERE / 'references/perreutt-user.webp'))
    if frame.isNull():
        raise RuntimeError('Missing original artwork')
    if not frame.hasAlphaChannel() or frame.pixelColor(frame.width() // 2, frame.height() // 2).alpha() != 0:
        raise RuntimeError('Expected the owner artwork with a transparent screen')
    output = HERE / 'tv-frame-perreutt-user.png'
    if not frame.save(str(output)):
        raise RuntimeError('Cannot save transparent cabinet')
    print(f'{output.name}: {frame.width()} x {frame.height()}; original transparency preserved')

if __name__ == '__main__':
    main()
