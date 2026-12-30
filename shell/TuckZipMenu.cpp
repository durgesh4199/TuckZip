// The TuckZip entry in Windows 11's right-click menu: "TuckZip" with Compress inside, and the
// two ways to extract when it is an archive.
// Windows loads this in its own helper process (dllhost.exe), never inside File Explorer.
// It only starts the TuckZip programs that sit next to it.
#define UNICODE
#define NOMINMAX
#include <windows.h>
#include <shlwapi.h>
#include <shobjidl_core.h>
#include <new>
#include <string>
#include <vector>
#include "types.h"          // made by make_menu.py: the archive types and the class id

static HMODULE self;
static long live;           // objects in use, so Windows knows when it can unload this

enum class Kind { Root, ExtractHere, ExtractTo, Compress };

static std::wstring App(const wchar_t* name = L"TuckZip.exe")
{
    wchar_t path[MAX_PATH * 4];
    GetModuleFileNameW(self, path, ARRAYSIZE(path));
    std::wstring text(path);
    return text.substr(0, text.find_last_of(L'\\') + 1) + name;
}

static std::wstring PathAt(IShellItemArray* items, DWORD i)
{
    std::wstring result;
    IShellItem* item;
    if (SUCCEEDED(items->GetItemAt(i, &item)))
    {
        wchar_t* path;
        if (SUCCEEDED(item->GetDisplayName(SIGDN_FILESYSPATH, &path))) { result = path; CoTaskMemFree(path); }
        item->Release();
    }
    return result;
}

static bool OneArchive(IShellItemArray* items)
{
    DWORD count = 0;
    if (!items || FAILED(items->GetCount(&count)) || count != 1) return false;
    IShellItem* item;
    if (FAILED(items->GetItemAt(0, &item))) return false;
    SFGAOF folder = 0;                          // a ZIP counts as a folder too, but it is also a stream
    item->GetAttributes(SFGAO_FOLDER | SFGAO_STREAM, &folder);
    item->Release();
    if ((folder & SFGAO_FOLDER) && !(folder & SFGAO_STREAM)) return false;
    auto path = PathAt(items, 0);
    auto type = PathFindExtensionW(path.c_str());
    if (wcslen(type) == 4 && iswdigit(type[1]) && iswdigit(type[2]) && iswdigit(type[3]))      // name.fzip.001
    {
        path.resize(path.size() - 4);
        type = PathFindExtensionW(path.c_str());
    }
    for (auto known : kTypes) if (!_wcsicmp(type, known)) return true;
    return false;
}

// Start TuckZip as an ordinary program, not as part of the menu's package.
static HRESULT Start(const std::wstring& app, const std::wstring& arguments)
{
    auto line = L"\"" + app + L"\"" + arguments;
    auto folder = app.substr(0, app.find_last_of(L'\\'));
    SIZE_T size = 0;
    InitializeProcThreadAttributeList(nullptr, 1, 0, &size);
    std::vector<BYTE> memory(size);
    STARTUPINFOEXW info = {};
    info.StartupInfo.cb = sizeof info;
    info.lpAttributeList = (LPPROC_THREAD_ATTRIBUTE_LIST)memory.data();
    if (!InitializeProcThreadAttributeList(info.lpAttributeList, 1, 0, &size)) return HRESULT_FROM_WIN32(GetLastError());
    DWORD outside = PROCESS_CREATION_DESKTOP_APP_BREAKAWAY_OVERRIDE;
    UpdateProcThreadAttribute(info.lpAttributeList, 0, PROC_THREAD_ATTRIBUTE_DESKTOP_APP_POLICY, &outside, sizeof outside,
                              nullptr, nullptr);
    PROCESS_INFORMATION process = {};
    auto ok = CreateProcessW(app.c_str(), &line[0], nullptr, nullptr, FALSE, EXTENDED_STARTUPINFO_PRESENT, nullptr,
                             folder.c_str(), &info.StartupInfo, &process);
    auto error = GetLastError();
    DeleteProcThreadAttributeList(info.lpAttributeList);
    if (!ok) return HRESULT_FROM_WIN32(error);
    AllowSetForegroundWindow(process.dwProcessId);
    CloseHandle(process.hThread);
    CloseHandle(process.hProcess);
    return S_OK;
}

template <class T> struct Object : T
{
    long refs = 1;
    Object() { InterlockedIncrement(&live); }
    virtual ~Object() { InterlockedDecrement(&live); }
    IFACEMETHODIMP QueryInterface(REFIID id, void** out) override
    {
        if (id != __uuidof(IUnknown) && id != __uuidof(T)) { *out = nullptr; return E_NOINTERFACE; }
        *out = static_cast<T*>(this);
        AddRef();
        return S_OK;
    }
    IFACEMETHODIMP_(ULONG) AddRef() override { return InterlockedIncrement(&refs); }
    IFACEMETHODIMP_(ULONG) Release() override
    {
        auto left = InterlockedDecrement(&refs);
        if (!left) delete this;
        return left;
    }
};

struct Command : Object<IExplorerCommand>
{
    Kind kind;
    explicit Command(Kind k) : kind(k) { }
    IFACEMETHODIMP GetTitle(IShellItemArray*, LPWSTR* text) override
    {
        return SHStrDupW(kind == Kind::Root ? L"TuckZip" : kind == Kind::ExtractHere ? L"Extract here"
                         : kind == Kind::ExtractTo ? L"Extract to..." : L"Compress", text);
    }
    IFACEMETHODIMP GetIcon(IShellItemArray*, LPWSTR* icon) override
    {
        *icon = nullptr;
        return kind == Kind::Root ? SHStrDupW((App() + L",0").c_str(), icon) : E_NOTIMPL;
    }
    IFACEMETHODIMP GetToolTip(IShellItemArray*, LPWSTR* text) override { *text = nullptr; return E_NOTIMPL; }
    IFACEMETHODIMP GetCanonicalName(GUID* id) override { *id = GUID_NULL; return S_OK; }
    IFACEMETHODIMP GetState(IShellItemArray* items, BOOL, EXPCMDSTATE* state) override
    {
        *state = (kind == Kind::ExtractHere || kind == Kind::ExtractTo) && !OneArchive(items) ? ECS_HIDDEN : ECS_ENABLED;
        return S_OK;
    }
    IFACEMETHODIMP GetFlags(EXPCMDFLAGS* flags) override
    {
        *flags = kind == Kind::Root ? ECF_HASSUBCOMMANDS : ECF_DEFAULT;
        return S_OK;
    }
    IFACEMETHODIMP EnumSubCommands(IEnumExplorerCommand** out) override;
    IFACEMETHODIMP Invoke(IShellItemArray* items, IBindCtx*) override
    {
        if (kind == Kind::Root || !items) return E_NOTIMPL;
        const std::wstring start = kind == Kind::ExtractHere ? L""
                                 : kind == Kind::ExtractTo ? L" --extract" : L" --compress";
        const auto app = kind == Kind::ExtractHere ? App(L"TuckZipHere.exe") : App();
        auto arguments = start;
        DWORD count = 0;
        items->GetCount(&count);
        for (DWORD i = 0; i < count; i++)
        {
            auto path = PathAt(items, i);
            if (path.empty()) continue;
            if (path.back() == L'\\') path += L'\\';                // so "C:\" doesn't escape the closing quote
            if (arguments.size() + path.size() > 30000)             // Windows' limit is 32,767: send the rest separately
            {
                auto result = Start(app, arguments);
                if (FAILED(result)) return result;
                arguments = start;
            }
            arguments += L" \"" + path + L"\"";
        }
        return arguments == start ? S_OK : Start(app, arguments);
    }
};

struct Commands : Object<IEnumExplorerCommand>
{
    ULONG next = 0;
    IFACEMETHODIMP Next(ULONG count, IExplorerCommand** out, ULONG* fetched) override
    {
        ULONG n = 0;
        static const Kind kinds[] = { Kind::ExtractHere, Kind::ExtractTo, Kind::Compress };
        for (; n < count && next < 3; n++, next++)
        {
            out[n] = new (std::nothrow) Command(kinds[next]);
            if (!out[n]) break;
        }
        if (fetched) *fetched = n;
        return n == count ? S_OK : S_FALSE;
    }
    IFACEMETHODIMP Skip(ULONG count) override { next += count; return next <= 3 ? S_OK : S_FALSE; }
    IFACEMETHODIMP Reset() override { next = 0; return S_OK; }
    IFACEMETHODIMP Clone(IEnumExplorerCommand** out) override { *out = nullptr; return E_NOTIMPL; }
};

IFACEMETHODIMP Command::EnumSubCommands(IEnumExplorerCommand** out)
{
    *out = kind == Kind::Root ? new (std::nothrow) Commands : nullptr;
    return *out ? S_OK : E_NOTIMPL;
}

struct Factory : Object<IClassFactory>
{
    IFACEMETHODIMP CreateInstance(IUnknown* outer, REFIID id, void** out) override
    {
        *out = nullptr;
        if (outer) return CLASS_E_NOAGGREGATION;
        auto command = new (std::nothrow) Command(Kind::Root);
        if (!command) return E_OUTOFMEMORY;
        auto result = command->QueryInterface(id, out);
        command->Release();
        return result;
    }
    IFACEMETHODIMP LockServer(BOOL lock) override { lock ? InterlockedIncrement(&live) : InterlockedDecrement(&live); return S_OK; }
};

STDAPI DllGetClassObject(REFCLSID clsid, REFIID id, void** out)
{
    *out = nullptr;
    CLSID ours;
    if (FAILED(CLSIDFromString(kClass, &ours)) || clsid != ours) return CLASS_E_CLASSNOTAVAILABLE;
    auto factory = new (std::nothrow) Factory;
    if (!factory) return E_OUTOFMEMORY;
    auto result = factory->QueryInterface(id, out);
    factory->Release();
    return result;
}

STDAPI DllCanUnloadNow() { return live == 0 ? S_OK : S_FALSE; }

BOOL APIENTRY DllMain(HMODULE module, DWORD reason, LPVOID)
{
    if (reason == DLL_PROCESS_ATTACH) { self = module; DisableThreadLibraryCalls(module); }
    return TRUE;
}
