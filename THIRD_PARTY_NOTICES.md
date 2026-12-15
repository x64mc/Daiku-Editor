# Third-party notices

Daiku Editor itself is released under the MIT License (see `LICENSE`).
It uses the following libraries, which keep their own licenses. Their full
license texts are installed with each package (for example in
`.venv\Lib\site-packages\<package>-<version>.dist-info\`). When Daiku Editor is
bundled into an executable, include those license texts with it.

| Library | License | Project |
| --- | --- | --- |
| pygame (with SDL 2) | GNU LGPL 2.1 (SDL: zlib License) | https://www.pygame.org/ |
| PyOpenGL / PyOpenGL-accelerate | BSD-style | https://github.com/mcfletch/pyopengl |
| nbtlib | MIT | https://github.com/vberlier/nbtlib |
| NumPy | BSD 3-Clause | https://numpy.org/ |
| Python (runtime, when bundled) | PSF License | https://www.python.org/ |

pygame is used unmodified, as a separately installed (dynamically loaded)
library. Under the LGPL, users may replace it with another compatible version;
a bundled executable must keep pygame and SDL as replaceable files.

## Reference: MCEdit-Unified

Daiku Editor is a new program modelled on MCEdit and MCEdit-Unified. The
behaviour, look and source code of MCEdit-Unified 1.5.6.0 served as a
reference, and parts of Daiku Editor follow its design. Daiku Editor is not a
fork and is not affiliated with the MCEdit / MCEdit-Unified developers. Thanks
to them for the editor that inspired this one.
MCEdit-Unified is distributed under the ISC License:

> ISC License
>
> Copyright (c) 2010-2012 David Rio Vierra
>
> Permission to use, copy, modify, and/or distribute this software for any
> purpose with or without fee is hereby granted, provided that the above
> copyright notice and this permission notice appear in all copies.
>
> THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES
> WITH REGARD TO THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF
> MERCHANTABILITY AND FITNESS. IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR
> ANY SPECIAL, DIRECT, INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES
> WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS, WHETHER IN AN
> ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING OUT OF
> OR IN CONNECTION WITH THE USE OR PERFORMANCE OF THIS SOFTWARE.

## Minecraft

NOT AN OFFICIAL MINECRAFT PRODUCT. NOT APPROVED BY OR ASSOCIATED WITH MOJANG
OR MICROSOFT. Minecraft is a trademark of Mojang Synergies AB.

Daiku Editor does not contain or distribute any Minecraft assets. Block
textures and models are read at run time from the Minecraft Java Edition
client that the user has installed (`%APPDATA%\.minecraft\versions\1.21.11\1.21.11.jar`).
The bundled block list (blocks_1_21_11.txt) contains block IDs only.
