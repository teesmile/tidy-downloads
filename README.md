# tidy-files

One Python file that tidies the files on your computer. It sorts Downloads, Desktop, Documents, Pictures, Videos and Music, plus loose documents and media in your home folder.

You see every move before anything happens. It never deletes a file or writes over one, and one command puts everything back where it was.

```
WHERE THINGS WOULD GO              things      size
~/Pictures/Screenshots                 38   30.9 MB
~/Pictures/WhatsApp                    26    9.5 MB
~/Documents/PDFs                       25   95.1 MB
~/Videos/Camera                         5    401 MB
~/Documents/Money and forms             4    800 KB
~/Downloads/Zip files                   4    205 MB
~/Documents/Garden plan                 3    4.8 MB
~/Documents/CV and applications         3    900 KB
...

Nothing has moved yet. The full list is in ~/Downloads/tidy-plan.txt

  To do it:     python3 ~/tidy.py apply
  To undo it:   python3 ~/tidy.py undo
```

It works on Linux and macOS as well as Windows. It needs Python 3.9 or newer, installs nothing and never goes online.

## Get it

Linux and macOS:

```sh
curl -o ~/tidy.py https://raw.githubusercontent.com/teesmile/tidy-files/main/tidy.py
python3 ~/tidy.py plan
```

Windows, in PowerShell:

```powershell
curl.exe -o $HOME\tidy.py https://raw.githubusercontent.com/teesmile/tidy-files/main/tidy.py
py $HOME\tidy.py plan
```

If Windows doesn't know `py`, get Python from [python.org](https://www.python.org/downloads/) first.

## Use it

| Command | What it does |
|---|---|
| `plan` | Looks, moves nothing and writes the full list to `tidy-plan.txt` in Downloads |
| `apply` | Does what the plan says |
| `undo` | Puts everything back. Run it again to go back one more run |
| `rules` | Shows the file your own rules go in |

The plan is a text file with one move per line:

```
~/Downloads/invoice-0042.pdf  =>  ~/Documents/Money and forms/invoice-0042.pdf
```

Read it before you apply it. Delete a line to leave that file alone, or change the right side to send it somewhere else.

Anything that changed in the last 7 days stays where it is, because you may still be working on it. To make that 3 days, run `plan --days 3`.

## Where things go

- Files that belong together travel together, like a video and its subtitles or a saved web page and its folder.
- If you have a folder called Garden plan, `garden-plan-v2.pdf` goes inside it. Four or more files that start with the same words get a folder too.
- Screenshots, WhatsApp photos, camera clips and AI images are sorted by where they came from.
- CVs, invoices and receipts, research papers and anything called "Project Something" each have a place.
- The rest goes by type, and a group with more than 20 things in it gets a folder per month.
- Exact copies go in `Downloads/Exact copies`, for you to check and delete.

## What it leaves alone

- files that are open or still downloading
- code projects, and anything that a launcher, shell script, scheduled job or browser extension points at
- keys, login files, password databases and VPN settings, going by their names
- clips used by a Kdenlive or Shotcut project you saved in the last 30 days
- folders you've already put in Documents, Pictures, Videos or Music
- any other folder, such as your own projects in your home folder

## Your own rules

`tidy.py rules` makes a small text file for them and tells you where it is. Each line is a folder, two or more spaces and a pattern:

```
Documents/Recipes            recipe|cookbook
Documents/Clients/Acme       \bacme\b
Pictures/Camping/{month}     camping
leave                        Desktop
```

Yours are tried before the built-in ones and the first match wins. The `leave` line keeps everything on the Desktop where it is.

When a pattern isn't enough, write a function in `rules.py`, in the same folder as `rules.txt`, and call it by its name with an @ in front. This one files a client's PDFs by month:

```python
# in rules.txt:   Documents/Clients/Acme   @acme
def acme(item, text, ctx, home):
    if "acme" in text and item.kind == "pdf":
        return "/" + tidy.month(item.when)
```

## Before you run it

It started as a way to clean up an Ubuntu laptop, and that's where it's had the most real use. Windows and macOS pass the same tests but have seen fewer real messes, so take a second look at the plan there.

If OneDrive, iCloud, Dropbox or Google Drive looks after your Documents or Pictures, whatever goes in there gets uploaded. The plan says how much when it can tell.

It doesn't know video editors other than Kdenlive and Shotcut. Others may ask where a clip went: point them at the new folder, or add a `leave` line for that clip before you start.

macOS asks whether your terminal may look in Downloads and Documents. It can't sort what it isn't allowed to see.

## Tests

```sh
python3 -m unittest discover -s tests
```

They run on made-up home folders and never touch yours. GitHub runs them on all the systems above after every change.

## License

[MIT](LICENSE)
