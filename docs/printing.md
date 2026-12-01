# Brother PT-P750W printing

Open a box, choose **Brother labels**, check the preview and choose how many copies to print. Stash starts with three. It prints the permanent given name, the current title, the readable code and the existing QR destination. Moving boxes and their assigned tags show the effective future room when one is set, for example **Room: Kitchen**. The effective room follows the current room until you choose a different future room. Storage labels omit the room. A label for an assigned tag also shows its tag and box codes. A title printed on tape or ordinary paper is readable by anyone handling the box.

## Printer and tape

The worker sends 180 dpi rasters to the PT-P750W over private Wi-Fi with raw TCP 9100. It samples the documented Brother status OID over SNMP. The owner supplies the printer's private IP address and SNMP community in a protected JSON file mounted read-only at `/run/stash-printer/config.json`. Replace the documentation address below with the actual private address.

```json
{"address":"192.0.2.10","community":"public"}
```

Run `python manage.py print_worker` with the same data volume as the web service. The normal Compose stack starts this worker. The worker and web process need access to the mounted configuration. Give Stash exclusive use of this printer during a job. The job API accepts label references and quantities. The model, network destination and bridge executable come from operator configuration.

Use standard 18 or 24 mm laminated TZe tape rated for automatic cutting. The selected width must match the cassette. The model has a 128-dot head. The renderer uses 112 dots on 18 mm tape and 128 dots on 24 mm tape. QR codes use integer modules with four modules of surrounding clear space. The length follows the text up to approximately 80 mm including nominal margins. Long titles and room names shrink to a readable limit and then show an ellipsis. Stash crops trailing white space. The cutter can add its own physical lead. PNG preview and exported SVG use the same raster. Print SVG at actual size or import the PNG at 180 dpi in P-touch Editor.

**Chain with half cuts, final full cut** groups a job in one stream. Stash uses its original Chain setting on every page of a multi-label job. The intermediate commands hold the tape, and the final command feeds and finishes the strip. On supported stock, the intended result is a single backing strip with separately peelable labels. Brother specifies laminated TZe tape for half cuts. Non-laminated TZe can produce individual full cuts. A one-copy job ends with a full cut. The two explicit individual cut settings remain available. Migration 0007 changes the untouched default to the chain setting. Check **Printer and queue → Cut option** if you previously saved another preference. Do not use this path for special stock requiring manual cutting. Jobs hold up to 50 physical labels and 1–20 copies per selection. The UI splits larger selections into jobs. Each job ends its own strip. A station's optional verification label remains one per verified sticker. [Brother cutter options](https://support.brother.com/g/b/sp/faqend.aspx?c=us&faqid=faqp00100033_000&lang=en&prod=p750weus).

### Wire format and cutter checks

All copies share one raster job. The original Stash **Chain** selection used the pinned `FinishBatchHalf` preset. Its cutter settings are `ESC i M 00` and `ESC i K 0C` on every page, including the last. It omits the cut-every-N command. Each intermediate page ends with `0C`, and only the final page ends with `1A` to feed and finish the strip. A one-copy job uses the standard single full-cut settings. Regression tests compare the complete two- and three-page byte streams on a compressible image with that original preset at both supported widths.

Two subsequent configurations requested automatic cutting every page. One also left chain mode open on intermediate pages. The other matched the cutter controls in Brother’s commercial-driver sample (`M 40`, `A 01`, `K 0C` throughout). During inspection, both configurations delivered individually cut labels on a printer reporting laminated tape. Restoring the original Chain controls produced two individually peelable labels on one backing strip, fully cut at the end, in a physical test on 24 mm laminated TZe tape. The printer still returned status `02` with error bytes `00/04` and acknowledged zero pages. Physical inspection established the result.

Each raster column expands to 16 bytes for the 128-pin head. When PackBits compression would exceed 16 bytes, the bridge sends the printer's specified 17-byte literal packet. The bridge tests decode complete multi-page payloads, check their cutter controls, and compare every output pin against the source image at both tape widths. [Brother raster reference, sections 2.2.3 and 4](https://download.brother.com/welcome/docp100064/cv_pte550wp750wp710bt_eng_raster_102.pdf).

## Understanding the queue

| Status | What happened |
| --- | --- |
| Queued | Stash accepted the job. You can cancel before the worker claims it. |
| Sending | The worker is checking the cassette, sending pages or waiting for their acknowledgements. |
| Sent to printer | Stash sent all label data. This Brother can finish a strip without acknowledging every page. If the strip is complete, you’re done. |
| Send interrupted | Stash shows how many complete label pages it sent before the interruption, when known. Count the physical labels and compare the box or tag codes before requesting any missing copies. |
| Check printer and labels | The printer reported a fault after the transfer. Check the indicated condition and the output. |
| Check printed labels | Stash lost the transfer result. Check the strip and loose labels below the cutter. |
| Confirmed by printer | The printer reported that the job finished. |
| Checked by household | A household member recorded that they inspected every physical label. |
| Could not start | The job stopped before Stash sent any label data. The detail gives the next step, such as closing the cassette cover. |
| On hold or cancelled | Older queued work needs a deliberate resume. A cancelled job will stay cancelled. |

The queue refreshes every two seconds while open. The printer panel dates its last check. **I checked all labels** optionally records a completed physical inspection. **Reprint deliberately** takes a fresh snapshot of every distinct box or tag in that job using its current title, room and assignment. When just one box needs a replacement, open it, choose **Brother labels** and set the quantity you need. The worker never automatically repeats a physical send. Lost HTTP responses and repeated station callbacks reuse their original request identity.

## Why completion can remain unknown

Brother's network flow uses a buffered TCP stream. A completed page write means Stash handed that page’s data to the socket. The device can still have output buffered. SNMP samples have no job identifier and brief acknowledgements can fall between polls.

Before a send, the bridge checks the cassette and requires a clean ready reading. A busy printer or a transient model-reserved report gets up to 20 seconds to clear. A documented fault such as an open cover prevents transmission. The TCP connection has a five-second setup timeout. Once connected, the bridge writes at most 4 KiB at a time with a fresh 60-second deadline for each progressing write. The whole job remains bounded to 30 seconds plus 12 seconds per page, with another ten seconds for the worker subprocess to exit.

The bridge starts polling after the first complete page write, closes the TCP stream when transmission ends and allows up to eight more seconds for acknowledgements, plus any in-flight status request. It counts only fresh completion reports (type `01`) for submitted pages. On this model, type `02` with only the reserved bytes `00/04` has occurred during physically verified successful prints. The bridge records that sample and keeps listening. A device fault with another error bit remains actionable. An idle reading, a tape-length counter change or a return to editing cannot confirm a job. [Brother raster reference, sections 4 and 5.6](https://download.brother.com/welcome/docp100064/cv_pte550wp750wp710bt_eng_raster_102.pdf).

## Daily clearing and support

Set `STASH_PRINT_TIME_ZONE` on the web service and worker to an IANA name, such as `Europe/London`. The default is UTC. On its first idle tick after **04:00** in that zone, the worker clears all jobs submitted before the cutoff from the visible queue and history. This includes failures, uncertain outcomes, unsent queued jobs and held jobs. A job already sending keeps the printer lock until it finishes. The next worker tick clears it. After downtime the worker applies the most recent cutoff before considering new work. Restarting the worker treats an interrupted send as uncertain. The bridge inherits the printer lock during transmission.

The database keeps a small private record of each cleared job with its idempotency key, outcome and technical counts. The archived job's label text, QR destinations and repeated observations are removed. Operators can inspect recent diagnostics locally, for example with `python manage.py shell -c 'from inventory.models import PrintJob; print(list(PrintJob.objects.order_by("-created").values("id","created","archived","state","detail","result")[:10]))'`. Record the job ID, reason, encoded and written bytes, complete pages sent and pages acknowledged when investigating. Written bytes include any partial final page. For bridges that report them, `ReservedReports` and `ReservedStatus` retain the model-reserved observation even when the last sample changed. Raw transport diagnostics remain in the private record. The household API presents plain-language outcomes for existing and new jobs.

## Physical acceptance

Use the usual preview and submit one three-copy TEST job on compatible laminated tape. The synthetic sample reads **Mabel**, **Sample box**, **Room: Kitchen** and **TEST**. Its QR opens the application home page. Lift the strip by one end. The backing should hold all three labels together, and each label should peel off at an intermediate cut. The final cut should separate the strip cleanly from the cassette. Count all labels and scan each QR on the intended phone. Compare that physical evidence with the displayed outcome and the technical counters. A subsequent one-copy test can verify a full end cut. Exercise 18 mm tape when available. A prepared raster, a readable screen preview or a successful network transmission cannot verify these physical results. [A4 paper labels](paper-labels.md).
