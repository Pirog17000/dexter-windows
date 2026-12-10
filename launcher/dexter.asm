; dexter.asm - the Dexter-1 launcher for Windows x64. MASM (ml64), no C runtime, kernel32 only.
;
;   dexter.exe [serve] [args]    the model server      -> python -m dexter_win.serve [args]
;   dexter.exe mcp [args]        the MCP for Claude    -> python -m dexter_win.mcp [args]
;
; The launcher finds the folder it lives in, points Hugging Face at the weights in <folder>\hf,
; and starts <folder>\env\Scripts\python.exe with its own stdin, stdout and stderr. Python runs
; inside a job object that Windows ends when the launcher ends, so killing the launcher never
; leaves a model on the GPU. The launcher then waits and exits with Python's exit code.
;
; Build: launcher\build.cmd

option casemap:none

extern GetModuleFileNameW:proc
extern GetCommandLineW:proc
extern SetEnvironmentVariableW:proc
extern GetStdHandle:proc
extern SetHandleInformation:proc
extern GetConsoleWindow:proc
extern SetConsoleCtrlHandler:proc
extern CreateJobObjectW:proc
extern SetInformationJobObject:proc
extern AssignProcessToJobObject:proc
extern CreateProcessW:proc
extern ResumeThread:proc
extern WaitForSingleObject:proc
extern GetExitCodeProcess:proc
extern GetLastError:proc
extern WriteFile:proc
extern ExitProcess:proc

PATH_CHARS              equ 1024            ; longest path of the launcher, in UTF-16 units
MAX_ARGUMENT_CHARS      equ 30000           ; CreateProcessW takes 32767 in all
COMMAND_CHARS           equ 32768

BLANK                   equ 20h
TAB                     equ 09h
QUOTE                   equ 22h
BACKSLASH               equ 5Ch

STD_INPUT_HANDLE        equ -10
STD_OUTPUT_HANDLE       equ -11
STD_ERROR_HANDLE        equ -12
HANDLE_FLAG_INHERIT     equ 1
INFINITE                equ 0FFFFFFFFh
CREATE_SUSPENDED        equ 00000004h
CREATE_NO_WINDOW        equ 08000000h
STARTF_USESTDHANDLES    equ 00000100h

; STARTUPINFOW
STARTUP_SIZE            equ 104
STARTUP_FLAGS           equ 60
STARTUP_STDIN           equ 80
STARTUP_STDOUT          equ 88
STARTUP_STDERR          equ 96

; PROCESS_INFORMATION
PROCESS_HANDLE          equ 0
THREAD_HANDLE           equ 8
PROCESS_INFO_SIZE       equ 24

; JOBOBJECT_EXTENDED_LIMIT_INFORMATION
JOB_EXTENDED_LIMITS     equ 9               ; JobObjectExtendedLimitInformation
JOB_LIMITS_SIZE         equ 144
JOB_LIMIT_FLAGS         equ 16
JOB_KILL_ON_CLOSE       equ 00002000h       ; JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE

.const

name_home       db 'DEXTER_HOME', 0
name_launcher   db 'DEXTER_LAUNCHER', 0
name_hf_home    db 'HF_HOME', 0
name_offline    db 'HF_HUB_OFFLINE', 0
name_telemetry  db 'HF_HUB_DISABLE_TELEMETRY', 0
text_one        db '1', 0
weights_folder  db '\hf', 0
; -I keeps the current folder and PYTHON* variables out of sys.path. -X utf8 keeps logs readable.
python_command  db '\env\Scripts\python.exe" -I -X utf8 -m dexter_win.', 0
module_serve    db 'serve', 0
module_mcp      db 'mcp', 0
failure_text    db 'dexter: could not start env\Scripts\python.exe from the folder of this launcher', 13, 10
FAILURE_LENGTH  equ $ - failure_text

.data?

self_path       dw PATH_CHARS dup (?)       ; this exe
home            dw PATH_CHARS dup (?)       ; its folder, no trailing backslash
wide_name       dw 64 dup (?)
wide_value      dw PATH_CHARS + 16 dup (?)
command         dw COMMAND_CHARS dup (?)
startup         db STARTUP_SIZE dup (?)
process_info    db PROCESS_INFO_SIZE dup (?)
job_limits      db JOB_LIMITS_SIZE dup (?)
exit_code       dd ?
written         dd ?

.code

; rsi = ASCII text, rdi = where to write it as UTF-16. Writes the terminator and leaves rdi on it,
; so the next put appends.
put_ascii proc
        xor     eax, eax
copy:   lodsb
        stosw
        test    al, al
        jnz     copy
        sub     rdi, 2
        ret
put_ascii endp

; rsi = UTF-16 text, rdi = where to write it. Leaves rdi on the terminator it wrote.
put_wide proc
copy:   lodsw
        stosw
        test    ax, ax
        jnz     copy
        sub     rdi, 2
        ret
put_wide endp

; rsi = UTF-16 text. Moves rsi past blanks and tabs.
skip_blanks proc
look:   mov     ax, [rsi]
        cmp     ax, BLANK
        je      step
        cmp     ax, TAB
        jne     done
step:   add     rsi, 2
        jmp     look
done:   ret
skip_blanks endp

; rsi = UTF-16 text, rdx = ASCII word. When the text starts with the word and a blank or the end
; follows, returns eax = 1 and rsi after the word. Otherwise eax = 0 and rsi stays.
take_word proc
        mov     r8, rsi
next:   movzx   eax, byte ptr [rdx]
        test    eax, eax
        jz      ended
        cmp     ax, [r8]
        jne     no
        inc     rdx
        add     r8, 2
        jmp     next
ended:  mov     ax, [r8]
        test    ax, ax
        jz      yes
        cmp     ax, BLANK
        je      yes
        cmp     ax, TAB
        jne     no
yes:    mov     rsi, r8
        mov     eax, 1
        ret
no:     xor     eax, eax
        ret
take_word endp

; rcx = ASCII name, rdx = UTF-16 value. Sets the variable for this process and its children.
set_variable proc
        push    rsi
        push    rdi
        sub     rsp, 40
        mov     rsi, rcx
        lea     rdi, wide_name
        call    put_ascii
        lea     rcx, wide_name
        call    SetEnvironmentVariableW
        add     rsp, 40
        pop     rdi
        pop     rsi
        ret
set_variable endp

; rcx = ASCII name. Sets the variable to "1".
set_flag proc
        push    rsi
        push    rdi
        sub     rsp, 40
        mov     [rsp + 32], rcx
        lea     rsi, text_one
        lea     rdi, wide_value
        call    put_ascii
        mov     rcx, [rsp + 32]
        lea     rdx, wide_value
        call    set_variable
        add     rsp, 40
        pop     rdi
        pop     rsi
        ret
set_flag endp

; ecx = STD_*_HANDLE. Returns that handle in rax, marked so the child inherits it.
inheritable_std proc
        push    rbx
        sub     rsp, 32
        call    GetStdHandle
        mov     rbx, rax
        mov     rcx, rax
        mov     edx, HANDLE_FLAG_INHERIT
        mov     r8d, HANDLE_FLAG_INHERIT
        call    SetHandleInformation
        mov     rax, rbx
        add     rsp, 32
        pop     rbx
        ret
inheritable_std endp

; Ctrl+C, Ctrl+Break and a closed console reach Python too, and Python decides. Saying "handled"
; here keeps the launcher alive until Python has ended, so it can pass the exit code on.
on_console_event proc
        mov     eax, 1
        ret
on_console_event endp

main proc
        sub     rsp, 88                         ; shadow space, six stack arguments, alignment

        ; --- where am I ---------------------------------------------------------------------
        xor     ecx, ecx
        lea     rdx, self_path
        mov     r8d, PATH_CHARS
        call    GetModuleFileNameW
        test    eax, eax
        jz      fail
        cmp     eax, PATH_CHARS
        jae     fail                            ; the path was cut short

        lea     rsi, self_path
        lea     rdi, home
        call    put_wide
        lea     rax, home
slash:  sub     rdi, 2                          ; cut the file name off: back to the last backslash
        cmp     rdi, rax
        jb      fail
        cmp     word ptr [rdi], BACKSLASH
        jne     slash
        mov     word ptr [rdi], 0

        ; --- environment of the child -------------------------------------------------------
        lea     rcx, name_home
        lea     rdx, home
        call    set_variable
        lea     rcx, name_launcher
        lea     rdx, self_path
        call    set_variable

        lea     rsi, home                       ; HF_HOME = <home>\hf
        lea     rdi, wide_value
        call    put_wide
        lea     rsi, weights_folder
        call    put_ascii
        lea     rcx, name_hf_home
        lea     rdx, wide_value
        call    set_variable

        lea     rcx, name_offline               ; the weights are on disk: no network at start
        call    set_flag
        lea     rcx, name_telemetry
        call    set_flag

        ; --- my own arguments ---------------------------------------------------------------
        call    GetCommandLineW
        mov     rsi, rax
        cmp     word ptr [rsi], QUOTE
        jne     bare
        add     rsi, 2
quoted: mov     ax, [rsi]                       ; "C:\some path\dexter.exe" ...
        test    ax, ax
        jz      named
        add     rsi, 2
        cmp     ax, QUOTE
        jne     quoted
        jmp     named
bare:   mov     ax, [rsi]                       ; dexter.exe ...
        test    ax, ax
        jz      named
        cmp     ax, BLANK
        je      named
        cmp     ax, TAB
        je      named
        add     rsi, 2
        jmp     bare
named:  call    skip_blanks

        lea     r13, module_serve               ; r13 = the Python module to run
        lea     rdx, module_mcp
        call    take_word
        test    eax, eax
        jz      serves
        lea     r13, module_mcp
        jmp     chosen
serves: lea     rdx, module_serve               ; the word "serve" may be left out
        call    take_word
chosen: call    skip_blanks
        mov     r14, rsi                        ; r14 = the arguments to pass on

        mov     rax, r14
count:  cmp     word ptr [rax], 0
        je      counted
        add     rax, 2
        jmp     count
counted:
        sub     rax, r14
        shr     rax, 1
        cmp     rax, MAX_ARGUMENT_CHARS
        ja      fail

        ; --- "<home>\env\Scripts\python.exe" -I -X utf8 -m dexter_win.<module> <arguments> ----
        lea     rdi, command
        mov     ax, QUOTE
        stosw
        lea     rsi, home
        call    put_wide
        lea     rsi, python_command
        call    put_ascii
        mov     rsi, r13
        call    put_ascii
        cmp     word ptr [r14], 0
        je      built
        mov     ax, BLANK
        stosw
        mov     rsi, r14
        call    put_wide
built:

        ; --- the child talks through my stdin, stdout and stderr ----------------------------
        mov     dword ptr [startup], STARTUP_SIZE
        mov     dword ptr [startup + STARTUP_FLAGS], STARTF_USESTDHANDLES
        mov     ecx, STD_INPUT_HANDLE
        call    inheritable_std
        mov     qword ptr [startup + STARTUP_STDIN], rax
        mov     ecx, STD_OUTPUT_HANDLE
        call    inheritable_std
        mov     qword ptr [startup + STARTUP_STDOUT], rax
        mov     ecx, STD_ERROR_HANDLE
        call    inheritable_std
        mov     qword ptr [startup + STARTUP_STDERR], rax

        lea     rcx, on_console_event
        mov     edx, 1
        call    SetConsoleCtrlHandler

        mov     r15d, CREATE_SUSPENDED          ; r15 = creation flags
        call    GetConsoleWindow
        test    rax, rax
        jnz     seen
        or      r15d, CREATE_NO_WINDOW          ; started without a console: do not pop one up
seen:

        ; --- a job that takes Python down with the launcher ---------------------------------
        xor     ecx, ecx
        xor     edx, edx
        call    CreateJobObjectW
        mov     r12, rax                        ; r12 = the job, or 0
        test    rax, rax
        jz      spawn
        mov     dword ptr [job_limits + JOB_LIMIT_FLAGS], JOB_KILL_ON_CLOSE
        mov     rcx, r12
        mov     edx, JOB_EXTENDED_LIMITS
        lea     r8, job_limits
        mov     r9d, JOB_LIMITS_SIZE
        call    SetInformationJobObject

spawn:  xor     ecx, ecx                        ; lpApplicationName
        lea     rdx, command                    ; lpCommandLine
        xor     r8d, r8d                        ; lpProcessAttributes
        xor     r9d, r9d                        ; lpThreadAttributes
        mov     qword ptr [rsp + 32], 1         ; bInheritHandles
        mov     qword ptr [rsp + 40], r15       ; dwCreationFlags
        mov     qword ptr [rsp + 48], 0         ; lpEnvironment: mine
        mov     qword ptr [rsp + 56], 0         ; lpCurrentDirectory: mine
        lea     rax, startup
        mov     qword ptr [rsp + 64], rax       ; lpStartupInfo
        lea     rax, process_info
        mov     qword ptr [rsp + 72], rax       ; lpProcessInformation
        call    CreateProcessW
        test    eax, eax
        jz      fail

        test    r12, r12                        ; it was created suspended, so it joins the job
        jz      resume                          ; before it runs a single instruction
        mov     rcx, r12
        mov     rdx, qword ptr [process_info + PROCESS_HANDLE]
        call    AssignProcessToJobObject
resume: mov     rcx, qword ptr [process_info + THREAD_HANDLE]
        call    ResumeThread

        mov     rcx, qword ptr [process_info + PROCESS_HANDLE]
        mov     edx, INFINITE
        call    WaitForSingleObject
        mov     rcx, qword ptr [process_info + PROCESS_HANDLE]
        lea     rdx, exit_code
        call    GetExitCodeProcess
        mov     ecx, exit_code
        call    ExitProcess

fail:   call    GetLastError
        mov     ebx, eax
        mov     ecx, STD_ERROR_HANDLE
        call    GetStdHandle
        mov     rcx, rax
        lea     rdx, failure_text
        mov     r8d, FAILURE_LENGTH
        lea     r9, written
        mov     qword ptr [rsp + 32], 0
        call    WriteFile
        mov     ecx, ebx
        test    ecx, ecx
        jnz     quit
        mov     ecx, 1
quit:   call    ExitProcess
main endp

end
