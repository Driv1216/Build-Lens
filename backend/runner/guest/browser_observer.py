"""Protected process/network inspection shared by the two fixed controllers."""
import os
import pathlib
import socket

def status(pid):
    return dict(line.split(':', 1) for line in pathlib.Path(f'/proc/{pid}/status').read_text().splitlines()
                if ':' in line)


def processes():
    result = []
    for path in pathlib.Path('/proc').iterdir():
        if not path.name.isdigit():
            continue
        try:
            # Chromium rewrites cmdline into one space-separated argv region.
            args = (path / 'cmdline').read_bytes()[:16384].replace(b'\0', b' ').split()
            if args and args[0].endswith(b'/chrome'):
                assert os.readlink(path / 'exe') == args[0].decode(), 'Chromium executable changed'
            result.append((int(path.name), args, status(path.name)))
        except (FileNotFoundError, ProcessLookupError):
            continue
    return result


def observe_renderers():
    children = processes()
    mains = [(pid, args, value) for pid, args, value in children
             if args and args[0].endswith(b'/chrome') and not any(a.startswith(b'--type=') for a in args)]
    renderers = [(pid, args, value) for pid, args, value in children if b'--type=renderer' in args]
    assert len(mains) == 1 and renderers, ('Actual Chromium children were not observed', len(mains), len(renderers))
    main_pid = mains[0][0]
    main_status = mains[0][2]
    main_filters = int(main_status['Seccomp_filters'])
    assert b'--remote-debugging-pipe' in mains[0][1]
    assert not any(a.startswith(b'--remote-debugging-port') for a in mains[0][1])
    assert [name for _, name in socket.if_nameindex()] == ['lo'], 'Unexpected network interface'
    listening = set()
    for table in ('/proc/net/tcp', '/proc/net/tcp6'):
        for row in pathlib.Path(table).read_text().splitlines()[1:]:
            fields = row.split()
            if fields[3] == '0A':
                listening.add(int(fields[1].split(':')[1], 16))
    assert listening == {3128}, 'Unexpected public browser or service port' 
    controller_user = os.readlink('/proc/self/ns/user')
    main_pidns = os.readlink(f'/proc/{main_pid}/ns/pid')
    observations = []
    for pid, args, value in renderers:
        assert b'--no-sandbox' not in args
        assert set(value['Uid'].split()) == {'65533'}, 'Renderer identity changed'
        assert value['CapEff'].strip() == '0000000000000000'
        assert value['NoNewPrivs'].strip() == '1'
        assert value['Seccomp'].strip() == '2'
        assert int(value['Seccomp_filters']) > main_filters, 'Renderer filter missing above browser baseline'
        userns = os.readlink(f'/proc/{pid}/ns/user')
        pidns = os.readlink(f'/proc/{pid}/ns/pid')
        assert userns != controller_user and pidns != main_pidns, 'Renderer namespaces ineffective'
        observations.append({'pid': pid, 'uid': 65533, 'capabilities': 0,
                             'no_new_privs': True, 'seccomp': 2,
                             'filters': int(value['Seccomp_filters']),
                             'user_namespace': userns, 'pid_namespace': pidns})
    return {"renderer_count":len(observations),"renderers":observations,
            "browser_baseline_filters":main_filters,"network_interfaces":["lo"],
            "renderer_isolation":True,"private_pipe":True}

def assert_browser_stopped():
    remaining=[pid for pid,args,_ in processes() if args and args[0].endswith(b"/chrome")]
    assert not remaining, "Browser processes survived context teardown"
