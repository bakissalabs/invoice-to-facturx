# Third-party notices

This repository is MIT-licensed (see `LICENSE`). It uses the following third-party work.

## factur-x (BSD-3-Clause)

Python dependency, not vendored. It attaches the CII XML to the PDF and marks it as PDF/A-3.
https://github.com/akretion/factur-x

```
Copyright (c) 2016-2023, Alexis de Lattre <alexis.delattre@akretion.com>
All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:
    * Redistributions of source code must retain the above copyright
      notice, this list of conditions and the following disclaimer.
    * Redistributions in binary form must reproduce the above copyright
      notice, this list of conditions and the following disclaimer in the
      documentation and/or other materials provided with the distribution.
    * The name of the authors may not be used to endorse or promote products
      derived from this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
"AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR
A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT
HOLDERS OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED
TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR
PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF
LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING
NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS
SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

## Bitstream Vera fonts

Every PDF in `data/dataset/facturx/` embeds subsets of Vera Sans, Vera Sans Bold and Vera Sans
Oblique, which ship with ReportLab. The photos are drawn with the same fonts.

```
Copyright (c) 2003 by Bitstream, Inc. All Rights Reserved. Bitstream
Vera is a trademark of Bitstream, Inc.

Permission is hereby granted, free of charge, to any person obtaining
a copy of the fonts accompanying this license ("Fonts") and associated
documentation files (the "Font Software"), to reproduce and distribute
the Font Software, including without limitation the rights to use,
copy, merge, publish, distribute, and/or sell copies of the Font
Software, and to permit persons to whom the Font Software is furnished
to do so, subject to the following conditions:

The above copyright and trademark notices and this permission notice
shall be included in all copies of one or more of the Font Software
typefaces.

The Font Software may be modified, altered, or added to, and in
particular the designs of glyphs or characters in the Fonts may be
modified and additional glyphs or characters may be added to the
Fonts, only if the fonts are renamed to names not containing either
the words "Bitstream" or the word "Vera".

This License becomes null and void to the extent applicable to Fonts
or Font Software that has been modified and is distributed under the
"Bitstream Vera" names.

The Font Software may be sold as part of a larger software package but
no copy of one or more of the Font Software typefaces may be sold by
itself.

THE FONT SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO ANY WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT
OF COPYRIGHT, PATENT, TRADEMARK, OR OTHER RIGHT. IN NO EVENT SHALL
BITSTREAM OR THE GNOME FOUNDATION BE LIABLE FOR ANY CLAIM, DAMAGES OR
OTHER LIABILITY, INCLUDING ANY GENERAL, SPECIAL, INDIRECT, INCIDENTAL,
OR CONSEQUENTIAL DAMAGES, WHETHER IN AN ACTION OF CONTRACT, TORT OR
OTHERWISE, ARISING FROM, OUT OF THE USE OR INABILITY TO USE THE FONT
SOFTWARE OR FROM OTHER DEALINGS IN THE FONT SOFTWARE.

Except as contained in this notice, the names of Gnome, the Gnome
Foundation, and Bitstream Inc., shall not be used in advertising or
otherwise to promote the sale, use or other dealings in this Font
Software without prior written authorization from the Gnome Foundation
or Bitstream Inc., respectively. For further information, contact:
fonts at gnome dot org.
```

## Validator container

`validator/` builds an image that downloads Mustang 2.17.0 (Apache-2.0,
https://www.mustangproject.org) from Maven Central, checked by SHA-256. Mustang embeds the
veraPDF validation library (GPL-3.0-or-later or MPL-2.0, https://verapdf.org) and Saxon-HE
(MPL-2.0, https://www.saxonica.com). The image also downloads the French BR-FR Schematron
(CTC-FR), compiled to XSLT, from the FNFE-MPE's repository https://github.com/fnfempe/France_RFE
at a pinned commit, checked by SHA-256. The repository is licensed Apache-2.0; the file's own
header names the EUPL. None of these is redistributed by this repository.

## Source invoices (MIT)

`data/source/` is a verbatim copy of the synthetic invoices of
https://github.com/bakissalabs/bank-reconciliation-agent, version 1.0.0, MIT, same author.

## Agent, API and review front

Python dependencies, not vendored, pinned in `uv.lock`: LangGraph and its SQLite checkpointer
(MIT, https://github.com/langchain-ai/langgraph), the MCP Python SDK (MIT,
https://github.com/modelcontextprotocol/python-sdk), Pydantic (MIT), HTTPX (BSD-3-Clause),
the OpenAI Python library (Apache-2.0), the Anthropic Python SDK (Apache-2.0), the Langfuse Python SDK
(MIT), python-multipart (Apache-2.0). The review front is built with Vite and TypeScript
(MIT and Apache-2.0), pinned in `web/package-lock.json`; nothing of them is shipped but the built
files.

The PA mock, reformock (MIT, https://github.com/bedis-elacheche/reformock, built from the fork
https://github.com/bakissalabs/reformock), and
[Langfuse](https://github.com/langfuse/langfuse) (MIT, its enterprise folders excepted, unused
here) run as containers under Compose and are not redistributed.
