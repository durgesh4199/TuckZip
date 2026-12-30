// "Extract here" for small archives: starts at once, because it needs neither .NET nor Python.
//     TuckZipHere.exe <archive>
//     TuckZipHere.exe --show <folder>      only highlight it (TuckZip.exe uses this after a big archive)
// It unpacks ordinary files and folders with the archive reader that is part of Windows (libarchive), into a
// new folder next to the archive. At anything else (a big or damaged archive, a password, links, odd names, files
// that the user should be warned about) it deletes what it made and lets TuckZip.exe do it, which can show progress and explain problems.
#define UNICODE
#define NOMINMAX
#include <windows.h>
#include <shellapi.h>
#include <exdisp.h>
#include <shobjidl.h>
#include <wrl/client.h>
#include <shlobj.h>
#include <shlwapi.h>
#include <string>
#include <vector>
#include <unordered_set>

using std::wstring;
using Microsoft::WRL::ComPtr;
static const LONGLONG kBiggest = 32 << 20;      // bigger archives are quicker with TuckZip's own engine
static const ULONGLONG kPatience = 1500;        // ms; after that the user should see progress

static std::vector<wstring> files, folders;     // what we made, in that order

static wstring Long(const wstring& path)
{
    if (path.compare(0, 4, L"\\\\?\\") == 0) return path;
    return path.compare(0, 2, L"\\\\") == 0 ? L"\\\\?\\UNC\\" + path.substr(2) : L"\\\\?\\" + path;
}

static bool EndsWith(const wstring& text, const wchar_t* end)
{
    auto n = wcslen(end);
    return text.size() > n && !_wcsicmp(text.c_str() + text.size() - n, end);
}

// The folder's name, as tuckzip.py would choose it. Empty for types that are left to it.
static wstring FolderName(const wstring& file)
{
    for (auto end : { L".tuck", L".fzip", L".tar.zst", L".tar.bz2", L".tar.gz", L".tar.xz", L".tzst", L".tbz2", L".tgz", L".txz",
                      L".zip", L".rar", L".tar", L".cab", L".7z" })
        if (EndsWith(file, end))
        {
            auto name = file.substr(0, file.size() - wcslen(end));
            if (StrStrIW(name.c_str(), L".part")) return L"";           // may be one of several volumes
            while (!name.empty() && (name.back() == L'.' || name.back() == L' ')) name.pop_back();
            return name;
        }
    return L"";
}

static bool SafePart(const wstring& part)
{
    if (part == L".." || part.back() == L'.' || part.back() == L' ' || part.size() > 255) return false;
    for (auto c : part) if (c < 32 || wcschr(L"<>:\"|?*", c)) return false;
    auto stem = part.substr(0, part.find(L'.'));
    while (!stem.empty() && stem.back() == L' ') stem.pop_back();
    for (auto device : { L"CON", L"PRN", L"AUX", L"NUL", L"CONIN$", L"CONOUT$" }) if (!_wcsicmp(stem.c_str(), device)) return false;
    return !(stem.size() == 4 && (!_wcsnicmp(stem.c_str(), L"COM", 3) || !_wcsnicmp(stem.c_str(), L"LPT", 3))
             && wcschr(L"0123456789\u00b9\u00b2\u00b3", stem[3]));
}

// Splits a name from the archive. False if TuckZip should look at it.
static bool Split(const wchar_t* name, std::vector<wstring>& parts)
{
    if (!name || !*name || *name == L'/' || *name == L'\\') return false;
    wstring part;
    for (auto p = name; ; p++)
    {
        if (*p && *p != L'/' && *p != L'\\') { part += *p; continue; }
        if (!part.empty() && part != L".")
        {
            if (!SafePart(part)) return false;
            parts.push_back(part);
        }
        part.clear();
        if (!*p) return true;
    }
}

// Names that _suspicious() in tuckzip.py may warn about. TuckZip.exe can show that.
static bool Suspicious(const wstring& name, bool downloaded)
{
    if (name.find_first_of(L"\u202d\u202e") != wstring::npos) return true;
    auto dot = name.find_last_of(L'.');
    if (dot == wstring::npos) return false;
    auto in = [](const wchar_t* list, const wstring& type) { return StrStrIW(list, (L" " + type + L" ").c_str()) != nullptr; };
    auto type = name.substr(dot + 1), stem = name.substr(0, dot);
    if (!in(L" exe scr pif com bat cmd vbs vbe js jse wsf wsh hta lnk ps1 msi cpl jar ", type)) return false;
    if (downloaded && in(L" scr pif vbs vbe jse wsf wsh hta lnk ", type)) return true;
    if (stem.find(L"     ") != wstring::npos) return true;
    while (!stem.empty() && stem.back() == L' ') stem.pop_back();
    dot = stem.find_last_of(L'.');
    return dot != wstring::npos && in(L" pdf doc docx xls xlsx ppt pptx txt rtf csv htm html jpg jpeg png gif bmp webp heic mp3 wav "
                                      L"mp4 avi mkv mov zip rar 7z ", stem.substr(dot + 1));
}

// Windows' note that the archive came from the internet, for the files in it. Empty if it has none.
static std::string MarkOf(const wstring& archive)
{
    auto file = CreateFileW((Long(archive) + L":Zone.Identifier").c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                            nullptr, OPEN_EXISTING, 0, nullptr);
    if (file == INVALID_HANDLE_VALUE) return "";
    char text[4097] = {};
    DWORD n = 0;
    ReadFile(file, text, 4096, &n, nullptr);
    CloseHandle(file);
    auto zone = StrStrIA(text, "ZoneId=");
    if (!zone || (zone[7] != '3' && zone[7] != '4')) return "";
    return std::string("[ZoneTransfer]\r\nZoneId=") + zone[7] + "\r\n";
}

static bool PutMark(const wstring& path, const std::string& mark)
{
    auto file = CreateFileW((path + L":Zone.Identifier").c_str(), GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                            nullptr, CREATE_ALWAYS, 0, nullptr);
    if (file == INVALID_HANDLE_VALUE) return GetLastError() == ERROR_INVALID_NAME;      // this drive can't keep it
    DWORD n = 0;
    auto ok = WriteFile(file, mark.data(), (DWORD)mark.size(), &n, nullptr) && n == mark.size();
    CloseHandle(file);
    return ok;
}

static void SetTime(HANDLE handle, long long seconds)
{
    auto ticks = (ULONGLONG)(seconds + 11644473600LL) * 10000000ULL;
    FILETIME time = { (DWORD)ticks, (DWORD)(ticks >> 32) };
    SetFileTime(handle, nullptr, nullptr, &time);
}

struct Library
{
    typedef void* P;
    P (*create)(); int (*formats)(P); int (*filters)(P); int (*open)(P, const wchar_t*, size_t); int (*next)(P, P*);
    SSIZE_T (*read)(P, void*, size_t); int (*release)(P);
    const wchar_t* (*name)(P); const wchar_t* (*hardlink)(P); unsigned short (*type)(P); long long (*mtime)(P);
    int (*timeKnown)(P); int (*encrypted)(P); long long (*size)(P); int (*sizeKnown)(P);
    bool Load()
    {
        auto dll = LoadLibraryExW(L"archiveint.dll", nullptr, LOAD_LIBRARY_SEARCH_SYSTEM32);
        if (!dll) return false;
        auto get = [&](auto& f, const char* n) { f = (std::remove_reference_t<decltype(f)>)GetProcAddress(dll, n); return f != nullptr; };
        return get(create, "archive_read_new") && get(formats, "archive_read_support_format_all")
            && get(filters, "archive_read_support_filter_all") && get(open, "archive_read_open_filename_w")
            && get(next, "archive_read_next_header") && get(read, "archive_read_data") && get(release, "archive_read_free")
            && get(name, "archive_entry_pathname_w") && get(hardlink, "archive_entry_hardlink_w")
            && get(type, "archive_entry_filetype") && get(mtime, "archive_entry_mtime")
            && get(timeKnown, "archive_entry_mtime_is_set") && get(encrypted, "archive_entry_is_encrypted")
            && get(size, "archive_entry_size") && get(sizeKnown, "archive_entry_size_is_set");
    }
};

static bool MakeFolder(const wstring& path, std::unordered_set<wstring>& known)
{
    if (known.count(path)) return true;
    if (!CreateDirectoryW(path.c_str(), nullptr)) return false;     // also when only the case differs
    folders.push_back(path);
    known.insert(path);
    return true;
}

static bool Unpack(Library& lib, const wstring& archive, const wstring& root)
{
    auto a = lib.create();
    if (!a) return false;
    struct Free { Library& l; void* a; ~Free() { l.release(a); } } release = { lib, a };
    lib.formats(a);
    lib.filters(a);
    if (lib.open(a, Long(archive).c_str(), 1 << 20) != 0) return false;

    std::unordered_set<wstring> known = { root };
    std::vector<std::pair<wstring, long long>> dates;
    std::vector<char> buffer(1 << 20);
    auto start = GetTickCount64();
    auto mark = MarkOf(archive);
    long long everything = 0;
    void* entry;
    int code;
    while ((code = lib.next(a, &entry)) == 0)
    {
        auto type = lib.type(entry);
        std::vector<wstring> parts;
        if ((type != 0100000 && type != 0040000) || lib.hardlink(entry) || lib.encrypted(entry)
            || !Split(lib.name(entry), parts)) return false;
        auto isFile = type == 0100000;
        if (parts.empty()) { if (isFile) return false; continue; }
        auto path = root;
        for (size_t i = 0; i < parts.size(); i++)
        {
            path += L"\\" + parts[i];
            if ((!isFile || i + 1 < parts.size()) && !MakeFolder(path, known)) return false;
        }
        auto date = lib.timeKnown(entry) ? lib.mtime(entry) : 0;
        if (!isFile) { dates.push_back({ path, date }); continue; }
        if (Suspicious(parts.back(), !mark.empty())) return false;

        auto file = CreateFileW(path.c_str(), GENERIC_WRITE, 0, nullptr, CREATE_NEW, FILE_ATTRIBUTE_NORMAL, nullptr);
        if (file == INVALID_HANDLE_VALUE) return false;
        files.push_back(path);
        long long total = 0;
        SSIZE_T n;
        auto ok = true;
        while (ok && (n = lib.read(a, buffer.data(), buffer.size())) != 0)
        {
            DWORD written;
            ok = n > 0 && WriteFile(file, buffer.data(), (DWORD)n, &written, nullptr) && written == (DWORD)n
                && GetTickCount64() - start < kPatience && (everything += n) < 1LL << 30;    // TuckZip.exe may ask first
            total += n;
        }
        if (ok && !mark.empty()) ok = PutMark(path, mark);
        if (ok) SetTime(file, date);
        CloseHandle(file);
        if (!ok || (lib.sizeKnown(entry) && total != lib.size(entry)) || GetTickCount64() - start >= kPatience) return false;
    }
    if (code != 1) return false;                // 1 is the end
    for (auto i = dates.rbegin(); i != dates.rend(); ++i)
    {
        auto folder = CreateFileW(i->first.c_str(), FILE_WRITE_ATTRIBUTES, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                                  nullptr, OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS, nullptr);
        if (folder != INVALID_HANDLE_VALUE) { SetTime(folder, i->second); CloseHandle(folder); }
    }
    return true;
}

// The folder that a File Explorer window, tab or the desktop shows. Null if it shows something else.
static ComPtr<IFolderView2> ViewOf(IDispatch* window, const wstring& path, int& rank)
{
    ComPtr<IServiceProvider> services;
    ComPtr<IShellBrowser> browser;
    ComPtr<IShellView> view;
    ComPtr<IFolderView2> folderView;
    ComPtr<IPersistFolder2> folder;
    PIDLIST_ABSOLUTE id = nullptr;
    PWSTR shown = nullptr;
    if (!window || FAILED(window->QueryInterface(IID_PPV_ARGS(&services)))
        || FAILED(services->QueryService(SID_STopLevelBrowser, IID_PPV_ARGS(&browser)))
        || FAILED(browser->QueryActiveShellView(&view)) || FAILED(view.As(&folderView))
        || FAILED(folderView->GetFolder(IID_PPV_ARGS(&folder))) || FAILED(folder->GetCurFolder(&id))) return nullptr;
    auto same = SUCCEEDED(SHGetNameFromIDList(id, SIGDN_FILESYSPATH, &shown)) && !_wcsicmp(shown, path.c_str());
    CoTaskMemFree(shown);
    CoTaskMemFree(id);
    if (!same) return nullptr;
    HWND handle = nullptr;
    view->GetWindow(&handle);
    rank = GetAncestor(handle, GA_ROOT) == GetForegroundWindow() ? 2 : IsWindowVisible(handle) ? 1 : 0;
    return folderView;
}

static bool IsSelected(IFolderView2* view, PCUITEMID_CHILD item)
{
    int count = 0;
    ComPtr<IShellItemArray> selected;
    ComPtr<IShellItem> first;
    ComPtr<IParentAndItem> parts;
    PITEMID_CHILD child = nullptr;
    if (FAILED(view->ItemCount(SVGIO_SELECTION, &count)) || count != 1 || FAILED(view->GetSelection(FALSE, &selected))
        || FAILED(selected->GetItemAt(0, &first)) || FAILED(first.As(&parts))
        || FAILED(parts->GetParentAndItem(nullptr, nullptr, &child))) return false;
    auto same = ILIsEqual((PCIDLIST_ABSOLUTE)child, (PCIDLIST_ABSOLUTE)item);
    CoTaskMemFree(child);
    return same;
}

// Selects the new folder where the user is looking at, or opens a window if nothing shows it.
static void Highlight(const wstring& made)
{
    if (FAILED(CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE))) return;
    PIDLIST_ABSOLUTE id;
    if (FAILED(SHParseDisplayName(made.c_str(), nullptr, &id, 0, nullptr))) return;
    auto parent = made.substr(0, made.find_last_of(L'\\'));
    if (parent.size() == 2) parent += L'\\';                            // "C:" means something else

    ComPtr<IFolderView2> best;
    auto bestRank = -1;
    auto consider = [&](IDispatch* window)
    {
        int rank;
        auto view = ViewOf(window, parent, rank);
        if (view && rank > bestRank) { best = view; bestRank = rank; }
    };
    ComPtr<IShellWindows> windows;
    if (SUCCEEDED(CoCreateInstance(CLSID_ShellWindows, nullptr, CLSCTX_ALL, IID_PPV_ARGS(&windows))))
    {
        long count = 0, handle;
        windows->get_Count(&count);
        VARIANT index = {}, none = {};
        index.vt = VT_I4;
        for (index.lVal = 0; index.lVal < count; index.lVal++)
        {
            ComPtr<IDispatch> window;
            if (windows->Item(index, &window) == S_OK) consider(window.Get());
        }
        index.lVal = CSIDL_DESKTOP;
        ComPtr<IDispatch> desktop;
        if (windows->FindWindowSW(&index, &none, SWC_DESKTOP, &handle, SWFO_NEEDDISPATCH, &desktop) == S_OK) consider(desktop.Get());
    }
    if (!best) SHOpenFolderAndSelectItems(id, 0, nullptr, 0);
    else
    {
        PCUITEMID_CHILD item = ILFindLastID(id);
        for (int i = 0; i < 15; i++)            // the window may need a moment to notice the new folder
        {
            best->SelectAndPositionItems(1, &item, nullptr, SVSI_SELECT | SVSI_DESELECTOTHERS | SVSI_ENSUREVISIBLE | SVSI_FOCUSED);
            if (IsSelected(best.Get(), item)) break;
            Sleep(100);
        }
    }
    CoTaskMemFree(id);
}

static bool Extract(const wstring& archive)
{
    WIN32_FILE_ATTRIBUTE_DATA info;
    auto slash = archive.find_last_of(L'\\');
    if (slash == wstring::npos || !GetFileAttributesExW(Long(archive).c_str(), GetFileExInfoStandard, &info)
        || (info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY)
        || ((LONGLONG)info.nFileSizeHigh << 32 | info.nFileSizeLow) > kBiggest) return false;
    auto name = FolderName(archive.substr(slash + 1));
    Library lib;
    if (name.empty() || !lib.Load()) return false;

    auto shown = archive.substr(0, slash + 1) + name;
    auto base = shown;
    for (int i = 2; !CreateDirectoryW(Long(shown).c_str(), nullptr); i++)
    {
        if (GetLastError() != ERROR_ALREADY_EXISTS) return false;
        shown = base + L" (" + std::to_wstring(i) + L")";
    }
    auto root = Long(shown);
    folders.push_back(root);
    if (Unpack(lib, archive, root))
    {
        SHChangeNotify(SHCNE_MKDIR, SHCNF_PATHW | SHCNF_FLUSHNOWAIT, shown.c_str(), nullptr);      // show it at once
        Highlight(shown);
        return true;
    }
    for (auto& path : files) DeleteFileW(path.c_str());
    for (auto i = folders.rbegin(); i != folders.rend(); ++i) RemoveDirectoryW(i->c_str());
    return false;
}

int WINAPI wWinMain(HINSTANCE, HINSTANCE, PWSTR, int)
{
    int count;
    auto arguments = CommandLineToArgvW(GetCommandLineW(), &count);
    auto show = arguments && count == 3 && !wcscmp(arguments[1], L"--show");
    if (!arguments || (count != 2 && !show)) return 2;
    std::vector<wchar_t> full(32768);
    if (!GetFullPathNameW(arguments[count - 1], (DWORD)full.size(), full.data(), nullptr)) return 2;
    wstring archive = full.data();
    if (show) { Highlight(archive); return 0; }
    if (Extract(archive)) return 0;

    GetModuleFileNameW(nullptr, full.data(), (DWORD)full.size());
    wstring self = full.data();
    auto folder = self.substr(0, self.find_last_of(L'\\'));
    auto app = folder + L"\\TuckZip.exe";
    auto line = L"\"" + app + L"\" --extract-here \"" + archive + L"\"";
    STARTUPINFOW start = { sizeof start };
    PROCESS_INFORMATION process;
    if (!CreateProcessW(app.c_str(), &line[0], nullptr, nullptr, FALSE, 0, nullptr, folder.c_str(), &start, &process)) return 1;
    AllowSetForegroundWindow(process.dwProcessId);
    return 0;
}
