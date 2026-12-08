# Kindle Paperwhite 3 (7th Gen, Firmware 5.16.2.1.1) - Jailbreak & Desk Hub Setup

Everything you need to copy onto your Kindle is already downloaded, extracted, and pre-configured inside:

- `E:\kindle-desk-hub\kindle_staging\1_COPY_TO_KINDLE_FOR_WINTERBREAK\`
- `E:\kindle-desk-hub\kindle_staging\2_COPY_TO_KINDLE_AFTER_JAILBREAK\`

---

## Important Note About the Post-Jailbreak Toolkit

If you saw older guides mentioning **Hotfix**, **MRPI**, **KUAL**, **renameotabin**, **USBNetwork**, and **FBInk**:

- **WinterBreak v2.1.0** (`jb.sh`, the modern `hdnext` stack) **already installs and executes** the Hotfix persistence layer (`gandalf` / `su`), automatic OTA binary renaming (`otaupd` -> `otaupd.bck`, `otav3` -> `otav3.bck`), **FBInk** (`/mnt/us/libkh/bin/fbink`), **KPM** (`Kindle Package Manager`), and **SH_Integration** (so `.sh` scripts in `documents/` show up as tappable icons in your Library).
- `kindlemodding.org` specifically marks legacy **KUAL** and the old `Update_hotfix_universal.bin` as obsolete for `hdnext` WinterBreak installs (flashing the legacy `.bin` over WinterBreak can overwrite scriptlet hooks).
- For **SSH**, Stage 2 includes KOReader's bundled **Dropbear SSH server** (`Kindle SSH 2222.sh`), giving you wireless SSH without needing MRPI or legacy USBNetwork.

---

## Stage 1: Jailbreak Your PW3 (`5.16.2.1.1`)

> **Prerequisite:** Confirm your PW3 is signed into (registered with) an Amazon account before starting. If your Kindle is unregistered and you do not want to sign in, use **LanguageBreak** from `kindlemodding.org` instead (LanguageBreak factory-resets the device).

1. **Enable Airplane Mode** on your Kindle and **Restart** it (`Settings -> Device Options -> Restart`).
2. **Plug the Kindle into your PC** via USB data cable.
3. *(Recommended safety check)* Delete any stray `update*.bin` or `update.bin.tmp.partial` file in the root of your Kindle drive if one exists.
   *(Optional extra safety)* Run `powershell -ExecutionPolicy Bypass -File E:\kindle-desk-hub\scripts\fill_kindle_disk.ps1 -KindleDriveRoot E:\` (replace with your Kindle's drive letter) to leave ~75 MB free so Amazon cannot download an OTA while Wi-Fi briefly turns on.
4. **Copy Stage 1 files:** Open `E:\kindle-desk-hub\kindle_staging\1_COPY_TO_KINDLE_FOR_WINTERBREAK\`, select **everything** inside it (including the hidden `.active_content_sandbox` folder, `mesquito`, and `apps`), and copy it to the **root directory** of your Kindle drive (replace files if prompted).
5. **Safely eject** your Kindle from Windows and unplug the USB cable.
6. On your Kindle home screen, tap the **Kindle Store** (shopping cart icon).
7. When prompted to turn off Airplane Mode, tap **Yes**.
8. When **Mesquito** opens, tap the **WinterBreak** icon.
9. Wait roughly **30 seconds**. Console text will scroll and the Kindle UI will restart automatically. Updates are now blocked and `sh_integration` + `KPM` + `FBInk` are installed!

*(If you created `fill_disk\` in step 3, you can delete that `fill_disk\` folder after the jailbreak finishes.)*

---

## Stage 2: Install KOReader + Wireless Desk Hub + Open Port 8080

1. Plug your newly jailbroken Kindle back into your PC via USB.
2. Open `E:\kindle-desk-hub\kindle_staging\2_COPY_TO_KINDLE_AFTER_JAILBREAK\` and copy **all three folders** (`koreader`, `desk_hub`, `documents`) into the **root directory** of your Kindle drive (merge with existing `documents/`).
3. *(Optional)* Verify `desk_hub\config.sh` contains your PC's Wi-Fi IP (`SERVER_URL="http://<YOUR_PC_IP>:8787"`). It was auto-populated during staging, and you can edit it anytime with Notepad.
4. Safely eject and unplug your Kindle.

You will now see **11 tappable 1-click books/icons** directly inside your Kindle Library:

| Kindle Library Item | What It Does |
| :--- | :--- |
| **Spotify Lyrics** | Switches the PC to Spotify mode and streams live synced lyrics + wall clock. |
| **Table Clock** | Shows the oversized desk Table Clock (syncs with PC online, or runs standalone offline on Kindle). |
| **Desk Lamp** | 100% standalone pure white screen + 24/24 frontlight (zero PC needed). |
| **Leaderboard** | Switches directly to your Leaderboard Showcase. |
| **Hosted PNGs** | Displays your uploaded PNG images or auto-slideshow. |
| **PC PDF Stream** | Displays the active PDF page from your PC wirelessly. |
| **Toggle Landscape** | 1-tap toggle between Portrait and Landscape (USB Right) right from your Kindle. |
| **Kindle Desk Hub** | Resumes whatever mode is currently selected in the PC Studio. |
| **Wireless Receiver :8080** | Opens TCP port **8080** on the Kindle itself and listens with LuaJIT + FBInk so your PC can push raw PNGs and frontlight levels straight to `http://<KINDLE_IP>:8080`. |
| **KOReader** | Launches the `kindlepw2` (`<= 5.16.2.1.1`) build of **KOReader** for PDFs, EPUBs, margin cropping, contrast boost, and wireless OPDS downloads from your PC. |
| **Kindle SSH (:2222)** | Starts/stops Dropbear SSH on port `2222` for wireless terminal access. |

*(To exit any running Desk Hub mode back to your Kindle Library, swipe down from the top of the screen and tap Home/Back.)*

---

## Stage 3: Wireless PC PDFs in KOReader (OPDS Catalog)

1. Double-click **`E:\kindle-desk-hub\Start_Kindle_Desk_Hub.bat`** on your PC.
2. If Windows prompts for firewall access (or if the Kindle cannot reach port `8787`), run:
   ```powershell
   powershell -ExecutionPolicy Bypass -File E:\kindle-desk-hub\scripts\open_windows_firewall.ps1
   ```
3. Drop any PDF into the **PC PDF Streamer & KOReader OPDS** panel in the web studio (`http://127.0.0.1:8787`).
4. Inside **KOReader** on your Kindle:
   - Open the top menu -> **Search (magnifying glass)** -> **OPDS catalog** -> **Add catalog**.
   - Name: `PC PDFs`
   - URL: `http://<YOUR_PC_LAN_IP>:8787/opds` (shown at the top of the Studio web page).
   - Tap to browse and download any PDF wirelessly straight onto your Kindle.
