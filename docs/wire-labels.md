# Wire-number labels

The shop prints a wire number on a heat-shrink sleeve or a self-laminating wrap. The number comes from the drawing wire list (`wire_list_rows` / **File → Export wire list…**): one row per wire, with the number and the from and to terminals. This export does not assign numbers, and it does not talk to a printer.

A blank number is unknown. A number that is `?` or starts with `?` is unreadable. Both print as `?` and are flagged. The net name and the wire label are not used as a number.

The printer model is not chosen yet. The first version writes a file the vendor's own program already imports, and a PDF of cells for a proof or for sheet labels. Driver, SDK, raster, and template-command code stays out until a model is named.

## How the programs take a job

Every program below can take a comma-separated file. The differences that change the file are: whether a row is one label, whether a copies column would be printed as text, and what the header checkbox is called. Serialization (a start value and a step) is the wrong tool. A wire list is not a sequence: `101`, `102`, `L1`, `24V`.

### Brady BMP21, BMP41, M611, M711, BMP71

Brady Workstation imports a spreadsheet or CSV through Advanced Import (Custom Designer, Text Labels, Print Partner) and through Data Automation. The first row is field names. Each later row is one label. A `.csv` file is comma-separated. Express Labels Mobile does the same: it opens `.csv`, `.txt`, and Excel, **First row is column header** is on by default, and the user picks which column fills the text box. **Exclude empty cells** is on by default.

Workstation also has a Sequence app, and Express Labels has Sequence. Those generate the next number. They are not an import of numbers the drawing already has.

Data Automation can map an optional control column onto **Label Copies**. Advanced Import and Express Labels have no such column: a copies cell placed on the label prints as text. The Brady file from PanelCAD therefore repeats a row for each sleeve and has no copies column.

Printers, from Brady's own chart and FAQ:

* **BMP21 / BMP21-PLUS** are retired. The M210 and M211 replaced them. The current compatibility chart's portable rows start at the BMP41. The M211 is listed as Express Labels, and as design-only for Workstation.
* **BMP41** and **BMP71** are Workstation, LabelMark 5, and LabelMark 6. They are not on the Express Labels printer list. LabelMark uses the same idea: first row field names, each later row a label. Those printers receive a job while they are connected. A Workstation file cannot be stored in their memory and printed later offline.
* **M611** is Workstation and Express Labels.
* **M710** replaced the BMP71. It is Workstation and, on the Bluetooth or Wi-Fi model, Express Labels. Brady's chart and Direct Print list do not name an **M711**. The same Workstation CSV is the file for every Brady printer on that chart. Direct Print (USB, Brady Printer Language) is inside Workstation and is not a file format. Data Automation still needs the Windows driver.

* https://support.bradyid.com/articles/en_US/Knowledge/How-Do-I-Import-Data-From-a-CSV-File-into-Brady-Workstation
* https://support.bradyid.com/articles/en_US/Knowledge/How-to-format-Excel-files-for-importing-into-Brady-software
* https://support.bradyid.com/articles/en_US/Knowledge/Custom-Designer-Advanced-Import
* https://support.bradyid.com/articles/en_US/Knowledge/Data-Automation-5-Steps-To-Set-Up-And-Configure-Data-Automation
* https://d37iyw84027v1q.cloudfront.net/Common/Data_automation_manual_Europe_English.pdf
* https://support.bradyid.com/s/article/How-to-Import-Excel-Data-in-the-Express-Labels-Mobile-App
* https://www.bradyid.com/software/expresslabelsmobile
* https://support.bradyid.com/articles/en_US/Knowledge/Brady-Printer-Software-Compatibility
* https://support.bradyid.com/s/article/Express-Labels-Mobile-App-Compatible-Printers
* https://www.bradyid.com/resources/guides/portable-printer-faqs
* https://support.bradyid.com/articles/en_US/Knowledge/Printers-that-can-direct-print-from-the-Brady-Workstation-software
* https://support.bradyid.com/s/article/Data-Import-in-LabelMark-6

### Brother PT-E550W, PT-E560BT, PT-P910BT, PT-P950NW

P-touch Editor imports a database: ACCDB, MDB, XLSX, XLS, CSV, or TXT. **File → Database → Connect…**, then **Header Row Contains Field Names** when the first row is names. **Database → Merge Into Layout** places a field on the label. **Database → Connect Fields** joins fields with a space, a comma, or a line break. The field names in the header become the merge names. Print the records from the Editor. On the PT-E560BT (and the E310BT / E510), a layout linked to that database can be transferred and printed from **Transferred Templates → Print from Database**.

P-touch Editor 6 lists the PT-E560BT and PT-P950NW under industrial wiring, and the PT-P910BT under home and office. All of them print a database from the Editor. The CSV is that database.

b-PAC is a Windows COM component. A program opens a normal `.lbl` or `.lbx` layout, sets the text of objects, and prints. b-PAC cannot open a layout that is already merged with a database. The program has to read the rows itself. There is no b-PAC call in this version.

Command modes differ by model, which is why this version does not send them:

* **PT-E550W.** The published developer manual is the raster command reference (PT-E550W / P750W / P710BT). Brother's command-manual index marks the PT-E550W as raster, and not ESC/P and not P-touch Template.
* **PT-P950NW.** Raster, ESC/P, and P-touch Template. Template mode means a layout designed in P-touch Editor, transferred with P-touch Transfer Manager, then filled by text from the host. The command reference for that mode is the PT-P900 / P900W / P950NW template manual.
* **PT-E560BT.** Editor database and transferred-template print from the database, as above. The mobile SDK lists it for template transfer. This note does not treat it as the P950NW template command set.
* **PT-P910BT.** P-touch Editor 6. The P950NW template manual does not list it.

* https://support.brother.ca/app/answers/detail/a_id/126424/~/import-a-database---p-touch-editor-5.x
* https://help.brother-usa.com/app/answers/detail/a_id/64025/~/how-do-i-create-and-transfer%2Fdownload-my-label-template-with-database-to-the
* https://support.brother.com/g/s/es/htmldoc/ptouch/e310bt/usen/html/GUID-CE60F119-350E-47E0-B387-220E63745490_1.html
* https://www.brother.co.uk/support/all-apps/p-touch-editor-6
* https://download.brother.com/pub/com/bpac/download/bPAC_SDK20.pdf
* https://atyourside.brother.co.uk/developer-centre/developer-resources
* https://download.brother.com/welcome/docp100064/cv_pte550wp750wp710bt_eng_raster_102.pdf
* https://www.brother.cn/minisite/b-pack/dev/dev/cf/index.htm
* https://download.brother.com/welcome/docp100252/cv_ptp900_chn_ptemp_104.pdf
* https://support.brother.com/g/s/es/htmldoc/mobilesdk/overview/supported-printer.html

### DYMO XTL 300, XTL 500, and Rhino

DYMO ID is the PC program for the XTL 300, the XTL 500, and the Rhino 6000+. Import into the data grid from Access, Excel, or text (`.csv` or tab-separated `.txt`). Check **Use first row as column headers** when the first row is names. Each row is one label. Drag a column onto the text box. Heat-shrink and laminated cable wrap are label types in that program. The print dialog's **Copies** applies to every label in the job (maximum 99), so a per-wire count has to be repeated rows, and Copies stays 1.

Serialization in DYMO ID increments up to five characters. Same limit as Brady: it generates numbers, it does not carry a wire list.

The Rhino 6000+ also works from its keypad. A keypad-only Rhino (the 5200 is the usual example) does not import this CSV. DYMO ID, or the PDF on sheet labels, is the path for that bench.

Laminated wire/cable wrap **sheet** labels print on an office laser. In the Laminated Cable Wrap editor, **Swap** selects the sheet. The PDF grid is the stand-in for that sheet when the cell size matches.

* https://www.dymorhino.com/user/products/large/DYMO-ID-User-Guide.pdf
* https://www.dymo.ca/support?cfid=software-faqs
* https://mediaserver.newellrubbermaid.com/industrial/Help/win/en/Content/What's%20New.htm
* https://www.dymo-express.co.uk/user/R6000plus_UserGuide_en.pdf

### Epson LabelWorks LW-PX400 and LW-PX800

Label Editor (Windows, from the LabelWorks download) and Label Editor Lite (Mac) import `.csv`, `.txt`, and Excel. **Import (Horizontal Text) → Load Import Data → Overwrite Current Data**, and check **Use first row as column headers**. Drag each column onto the layout. Each row becomes one label. The print dialog has a Copies box for the job, so Copies stays 1 and repeated rows are the sleeves.

Cable label types can be an alphanumeric sequence or **Blank / Data importing**. The sequence is a start and a step. Data importing is the wire list. The manual also says a self-laminating or heat-shrink file cannot be sent with the Data Transfer Tool, so those labels print from the PC.

Label Editor Mobile is the phone app for the LW-PX400 and LW-PX800 and can import a CSV. The desktop Editor is the one with the header checkbox described above.

Tape widths published for the PX800 include 4, 6, 9, 12, 18, 24, and 36 mm. Shrink-tube names on that printer are diameters, not the print width. The PDF presets are print widths.

* https://download4.epson.biz/sec_pubs/bs/html/m001248/en/chapter3_3.html
* https://files.support.epson.com/docid/cpd4/cpd40145/source/label_printers/source/computer/label_editor/tasks/label_editor_importing_data.html
* https://download4.epson.biz/sec_pubs/bs/html/m001248/en/chapter3_4.html
* https://labelworks.epson.com/pages/label-editor-mobile
* https://cdn.automationdirect.com/static/manuals/epsonprinters/lwpx400instructionmanual.pdf

### Windows driver and a PDF on sheets

Each vendor ships a driver. Brady's chart says Workstation can also print to any installed Windows driver, and that very old drivers are untested. Printing a PDF through that driver works for sheet stock and for a proof. It does not select a heat-shrink cartridge, a cutter, or a tape width. Those stay with the vendor program and the CSV.

DYMO's sheet labels are the case the PDF is aimed at: a grid of cells on letter paper, one cell per sleeve, cell size equal to the tape or sleeve width the shop picked.

## Recommendation

Keep one wire-label job in PanelCAD. Give the shop two files:

1. A CSV in the column layout of the program they already run. They map the columns once, leave serialization off, and print. Generic CSV is the PanelCAD file (copies and the flag stay in columns, one row per label). Brady, P-touch Editor, DYMO ID, and Epson Label Editor each get their own header, and a repeated row for every physical sleeve, because a copies column would print as text or would multiply the whole job.
2. A PDF of cells on letter paper at a preset width, for a proof and for sheet labels through an ordinary driver.

Do not add a driver, b-PAC, ESC/P, raster, or P-touch Template commands until the model is known. The PT-E550W manual and the PT-P950NW manual are not the same job.

## What PanelCAD writes

**File → Export → Wire Labels…** and `panelcad electrical wire-labels JOB.pcad.yaml --out labels.csv`.

Options:

* One label per wire number after dedupe. Dedupe is on by default. It collapses labels that would print the same text. Flagged `?` labels are not collapsed.
* **One per wire end** prints two copies of each remaining label. This is applied after dedupe, so two segments that share a number still become two sleeves, not four. Turn dedupe off for two sleeves per segment.
* **From / to** adds the wire list's from and to terminals. Off, those cells are empty.
* **Copies** is 1 to 99, multiplied by the per-end pair.
* **Sort by wire number** is on by default (numeric, then `d-d`, then text). Flagged labels sort last, in wire-list order.

### CSV

UTF-8, no byte-order mark, comma, Windows line endings. Header row always.

| Target | Header | Rows |
| --- | --- | --- |
| Generic | `wire_number,from,to,copies,flag` | One row per label. `copies` is the sleeve count. `flag` is `unknown`, `unreadable`, or empty. |
| Brady Workstation | `Wire Number,From,To` | One row per sleeve. Map **Wire Number** in Advanced Import or Express Labels. Leave From and To off the label when they are empty. |
| P-touch Editor | `Text,FromTo` | One row per sleeve. Check **Header Row Contains Field Names**. `FromTo` is already `from -> to`, so one merge field is enough. |
| DYMO ID | `Label,Detail` | One row per sleeve. Check **Use first row as column headers**. Map **Label** onto the text box. Set print Copies to 1. |
| Epson Label Editor | `Text1,Text2` | One row per sleeve. Check **Use first row as column headers**. Place Text1, and Text2 only when from/to is on. Set print Copies to 1. |

`from -> to` uses the wire list's own from and to strings (`K1.A1`), joined with ` -> `.

### PDF presets

Letter page (215.9 × 279.4 mm). Cells are the print width by a label length, with a 2 mm gap. The border is a cut guide on the sheet. The page footer carries the flagged count, outside the cells, so a sleeve does not gain an extra word.

| Preset | Cell |
| --- | --- |
| `6mm` | 6 × 25.4 mm. Narrow tape, Brady 1/4 in, DYMO 6 mm. |
| `9mm` | 9 × 25.4 mm. |
| `12mm` | 12 × 50.8 mm. Half-inch tape. 50.8 mm is the DYMO heat-shrink default length. |
| `18mm` | 18 × 50.8 mm. |
| `24mm` | 24 × 50.8 mm. |
| `36mm` | 36 × 50.8 mm. Epson PX800 wide tape. |
| `50mm` | 50.8 × 50.8 mm. DYMO 2 in heat-shrink width. |

`--width-mm` and `--length-mm` override the preset. A cell that does not fit the letter page is refused.
