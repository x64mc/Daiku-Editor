"""The notice at the first start: asked until agreed, then never again. Args: out."""
import json
import sys
from pathlib import Path


def main():
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    fails = []

    def check(name, ok):
        print(("PASS " if ok else "FAIL ") + name, flush=True)
        if not ok:
            fails.append(name)

    from daiku import preferences
    from daiku.recent import settings_directory
    stored = settings_directory() / "notice.json"
    check("a fresh settings folder: not agreed yet", not stored.exists() and not preferences.notice_accepted())

    import pygame
    import daiku.pygame_app as pa  # first: PyOpenGL options
    from daiku.i18n import tr
    from OpenGL.GL import glFinish, glReadPixels, GL_RGB, GL_UNSIGNED_BYTE
    import numpy as np
    app = pa.PygameEditor(); pygame.display.flip = glFinish
    app._ask_save_changes = lambda: False
    asked = []
    answer = [False]

    def ask(message, details, buttons, default=None, cancel=None, keys=None):
        asked.append({"message": message, "details": tuple(details), "buttons": tuple(buttons),
                      "default": default, "cancel": cancel})
        return answer[0]

    app._ask = ask

    # Quit: nothing is kept, and it is asked again.
    check("Quit: not accepted", app._accept_notice() is False and len(asked) == 1)
    check("Quit: nothing written", not stored.exists() and not preferences.notice_accepted())
    q = asked[0]
    print("question:", tr(q["message"]), "|", " / ".join(tr(line) for line in q["details"]), "|",
          [tr(b[0]) for b in q["buttons"]], flush=True)
    check("two buttons: Quit, Agree and start", [b for b in q["buttons"]] == [("Quit", False), ("Agree and start", True)])
    check("closing the window or Esc quits", q["cancel"] is False)
    text = " ".join(q["details"])
    check("says alpha, no warranty, back up, liability, LICENSE",
          all(word in text for word in ("alpha", "no warranty", "back up", "not liable", "gross negligence", "LICENSE")))
    if tr("Quit") != "Quit":  # a translated run: every line has its translation
        check("every line is translated", all(tr(s) != s for s in (q["message"], *q["details"], "Agree and start")))

    # As drawn: the box fits the window with room to spare.
    app.modal = {"message": q["message"], "details": q["details"], "buttons": q["buttons"], "default": q["default"]}
    (x, y, w, h), rects = app._modal_layout()
    widest = max(40 + app._text_width(line, 13) for line in q["details"])
    print("box:", int(w), "x", int(h), "window:", app.size, "widest line:", int(widest), flush=True)
    check("the widest line fits the box", widest <= w and w <= app.size[0] - 20 and h <= app.size[1] - 20)
    for _ in range(3):
        app._draw()
    width, height = app.size
    px = np.frombuffer(glReadPixels(0, 0, width, height, GL_RGB, GL_UNSIGNED_BYTE), np.uint8).reshape(height, width, 3)[::-1]
    pygame.image.save(pygame.surfarray.make_surface(px.swapaxes(0, 1).copy()), str(out / "notice.png"))
    app.modal = None

    # Agree: kept in the settings folder, not asked again.
    answer[0] = True
    check("Agree: accepted", app._accept_notice() is True and len(asked) == 2)
    check("Agree: written", stored.exists() and json.loads(stored.read_text(encoding="utf-8")) == {"accepted": preferences.NOTICE_VERSION}
          and preferences.notice_accepted())
    check("the next time: not asked", app._accept_notice() is True and len(asked) == 2)

    # A changed notice (a higher number) is shown again.
    stored.write_text(json.dumps({"accepted": preferences.NOTICE_VERSION - 1}), encoding="utf-8")
    check("an older agreement does not count", not preferences.notice_accepted())
    stored.write_text("not json", encoding="utf-8")
    check("a broken file does not count", not preferences.notice_accepted())
    stored.unlink()

    # The program itself: Quit at the notice ends it before the first screen.
    answer[0] = False
    app._open_entity_jar = lambda: None
    app.run()
    check("run: asked once more, then stopped", len(asked) == 3 and app.running is False and not stored.exists())
    print("FAILS", fails, flush=True)


if __name__ == "__main__":
    main()
