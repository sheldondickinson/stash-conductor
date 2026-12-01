# Bulk boxes and A4 paper labels

Open **Pack → Create boxes in bulk**. Choose the number of boxes and copies per box. The default twelve boxes and three copies produce 36 labels on two A4 sheets. Each box has a permanent code and an automatically assigned given name. Its optional single-line title describes what is inside. A title can change while packing.

Choose a batch name, physical location and destination room if useful. Stash commits the boxes, batch membership, names and request receipt together. Previewed identities are reserved only when the creation succeeds. After a lost response, reopen bulk creation and resume the saved request. Check **Box batches** if another person already created the boxes.

Download the PDF after creation. Use **Download A4 labels** on the saved batch to recover a failed download. To print again, select the existing batch or specific boxes, set 1–20 copies and download another sheet. The PDF reads the current title and saved name. A moving box also shows its future room when one is set, for example **Room: Kitchen**. The future room follows the current room until you choose a different one. Storage box labels omit the room. All your previously attached labels open the same box.

Print A4 portrait at actual size or 100 percent, single sided. The sheet has four columns and six rows, with a 10 mm margin. The labels for each box appear consecutively across rows, and continue onto the next sheet when needed. Partial sheets leave unused cells blank. Cut on the light guides and attach a label to the top and visible sides. Keep tape bubbles and folds away from the QR. Scan one physical sample with your phone before a larger run.

Each label shows the saved given name, code, title and a 27 mm vector QR with four quiet modules around it. The room has its own bold line. Long titles and room names use a smaller size and then an ellipsis. The permanent URL uses the existing `/c/<code>` route, so scanning an old label opens today's inventory. The printed title is visible on the outside of the box. Signing in protects the online contents, photos and history.

The PDF is an authenticated read and can be generated without a printer or a tag station. Rendering an existing batch creates no boxes or tags. The API accepts `copies=1` through `copies=20` on both PDF endpoints and defaults to 3. ReportLab embeds the label fonts and reuses vector QR forms across copies. [Brother tape labels](printing.md).
