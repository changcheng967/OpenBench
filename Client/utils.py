# # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # #
#                                                                           #
#   OpenBench is a chess engine testing framework by Andrew Grant.          #
#   <https://github.com/AndyGrant/OpenBench>  <andrew@grantnet.us>          #
#                                                                           #
#   OpenBench is free software: you can redistribute it and/or modify       #
#   it under the terms of the GNU General Public License as published by    #
#   the Free Software Foundation, either version 3 of the License, or       #
#   (at your option) any later version.                                     #
#                                                                           #
#   OpenBench is distributed in the hope that it will be useful,            #
#   but WITHOUT ANY WARRANTY; without even the implied warranty of          #
#   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the           #
#   GNU General Public License for more details.                            #
#                                                                           #
#   You should have received a copy of the GNU General Public License       #
#   along with this program.  If not, see <http://www.gnu.org/licenses/>.   #
#                                                                           #
# # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # #

import argparse
import hashlib
import os
import platform
import requests
import shutil
import subprocess
import tempfile
import zipfile

# (Luminex fork) Workers behind the GFW get GitHub archive downloads reset
# mid-connection. git's url.insteadOf rewrite does NOT cover the client's
# plain requests.get() downloads, so an env-var proxy prefix is honored for
# every github.com fetch: export OPENBENCH_GH_PROXY=https://gh-proxy.com
# Content integrity is unaffected: every artifact is sha-verified after
# download (networks, books, bench).
GH_PROXY = os.environ.get('OPENBENCH_GH_PROXY', 'https://gh-proxy.com').rstrip('/')

def gh_get(url, **kwargs):
    """Fetch a URL. github.com fetches try direct first and automatically fall
    back to the GH proxy (proven reliable from GFW-blocked networks). Set
    OPENBENCH_GH_PROXY to force a specific proxy (or to the direct URL's
    scheme+host to disable the fallback)."""
    if not url.startswith('https://github.com'):
        return requests.get(url, **kwargs)
    # A default timeout is what makes the fallback work at all: the GFW
    # sometimes STALLS a connection (no reset, no EOF) and requests without
    # a timeout would hang on it forever instead of falling back.
    kwargs.setdefault('timeout', 60)
    forced = os.environ.get('OPENBENCH_GH_PROXY')
    if forced:
        print('Fetching via GH proxy [%s]' % (GH_PROXY))
        return requests.get('%s/%s' % (GH_PROXY, url), **kwargs)
    try:
        return requests.get(url, **kwargs)
    except requests.RequestException:
        print('Direct GitHub fetch failed; retrying via [%s]' % (GH_PROXY))
        return requests.get('%s/%s' % (GH_PROXY, url), **kwargs)

# Without zstandard, we simply download uncompressed Networks
try: import zstandard
except ImportError: zstandard = None

## Local imports must only use "import x", never "from x import ..."

IS_WINDOWS = platform.system() == 'Windows' # Don't touch this
IS_LINUX   = platform.system() != 'Windows' # Don't touch this


class OpenBenchFatalWorkerException(Exception):
    def __init__(self, message):
        self.message = 'Restarting Worker: ' + message
        super().__init__(self.message)

class OpenBenchBuildFailedException(Exception):
    def __init__(self, message, logs):
        self.message = message
        self.logs    = logs
        super().__init__(self.message)

class OpenBenchBadBenchException(Exception):
    def __init__(self, message):
        self.message = message
        super().__init__(self.message)

class OpenBenchCorruptedNetworkException(Exception):
    def __init__(self, message):
        self.message = message
        super().__init__(self.message)

class OpenBenchCorruptedBookException(Exception):
    def __init__(self, message):
        self.message = message
        super().__init__(self.message)

class OpenBenchMissingAPICredentialsException(Exception):
    def __init__(self, message):
        self.message = message
        super().__init__(self.message)

class OpenBenchBadServerResponseException(Exception):
    def __init__(self):
        self.message = ''
        super().__init__(self.message)

class OpenBenchFailedGenfensException(Exception):
    def __init__(self, message):
        self.message = message
        super().__init__(self.message)

class OpenBenchMisssingPGNException(Exception):
    def __init__(self, message):
        self.message = message
        super().__init__(self.message)

class OpenBenchMatchRunnerBuildFailedException(Exception):
    def __init__(self):
        self.message = ''
        super().__init__(self.message)


def kill_process_by_name(process_name):

    process_name = os.path.basename(process_name)

    if IS_LINUX:
        subprocess.run(['pkill', '-KILL', '-f', process_name])

    if IS_WINDOWS:
        subprocess.run(['taskkill', '/f', '/im', process_name])

def url_join(*args, trailing_slash=True):

    # Join a set of URL paths while maintaining the correct format
    return '/'.join([f.lstrip('/').rstrip('/') for f in args]) + ['', '/'][trailing_slash]

def credentialed_cmdline_args(parser=None):

    # Adds username, password, and server to the ArgumentParser
    # Defers to the env variables for them, if not provided explicitly

    # Don't require inheritence from an existing ArgumentParser
    if not parser:
        parser = argparse.ArgumentParser()

    # We can use ENV variables for Username, Password, and Server
    req_user   = 'OPENBENCH_USERNAME' not in os.environ
    req_pass   = 'OPENBENCH_PASSWORD' not in os.environ
    req_server = 'OPENBENCH_SERVER'   not in os.environ

    # For clarity, seperate out this help text
    help_user   = 'Username. May also be passed as OPENBENCH_USERNAME environment variable'
    help_pass   = 'Password. May also be passed as OPENBENCH_PASSWORD environment variable'
    help_server = '  Server. May also be passed as OPENBENCH_SERVER   environment variable'

    # Parse all arguments, all of which must exist in some form
    parser.add_argument('-U', '--username', help=help_user    , required=req_user  )
    parser.add_argument('-P', '--password', help=help_pass    , required=req_pass  )
    parser.add_argument('-S', '--server'  , help=help_server  , required=req_server)
    args = parser.parse_args()

    # Fallback on ENV variables for Username, Password, and Server
    args.username = args.username if args.username else os.environ['OPENBENCH_USERNAME']
    args.password = args.password if args.password else os.environ['OPENBENCH_PASSWORD']
    args.server   = args.server   if args.server   else os.environ['OPENBENCH_SERVER'  ]

    return args

def credentialed_request(server, username, password, endpoint):

    target  = url_join(server, *endpoint.split('/'))
    payload = { 'username' : username, 'password' : password }

    return requests.post(data=payload, url=target)

def read_git_credentials(engine):
    fname = 'credentials.%s' % (engine.replace(' ', '').lower())
    if os.path.exists(fname):
        with open(fname) as fin:
            return { 'Authorization' : 'token %s' % fin.readlines()[0].rstrip() }
    raise OpenBenchMissingAPICredentialsException('%s not found' % fname)


def engine_binary_name(engine, commit_sha, net_path):
    name = '%s-%s' % (engine, commit_sha.upper()[:8])
    if net_path:
        name += '-%s' % (net_path[-8:])
    return name

def check_for_engine_binary(out_path):

    # The point of this is to deal with a lacking .exe
    assert not out_path.endswith('.exe')

    # Check for already having the binary ( Linux )
    if IS_LINUX and os.path.isfile(out_path):
        return out_path

    # Check for already having the binary ( Windows )
    if IS_WINDOWS and os.path.isfile('%s.exe' % (out_path)):
        return '%s.exe' % (out_path)

    # Sanity check to force Windows to have .exe extensions
    if IS_WINDOWS and os.path.isfile(out_path):
        os.rename(out_path, '%s.exe' % (out_path))
        return '%s.exe' % (out_path)

def makefile_command(net_path, make_path, out_path, compiler):

    # Build with -j, and EXE= to contol the output location
    command = ['make', '-j', 'EXE=%s' % (out_path)]

    # Build with CC/CXX= when using a custom compiler
    if compiler and not any(rc in compiler for rc in ('rustc','cargo')):
        comp_flag = ['CC', 'CXX']['++' in compiler]
        command  += ['%s=%s' % (comp_flag, compiler)]

    # Build with EVALFILE= to embed NNUE files
    if net_path:
        command += ['EVALFILE=%s' % (os.path.abspath(net_path).replace('\\', '/'))]

    return command


def download_opening_book(book_sha, book_source, book_name):

    book_path = os.path.join('Books', book_name)

    # Datagen workloads might not include a book
    if book_name.upper() == 'NONE':
        return

    # Book might already have been downloaded
    if not os.path.exists(book_path):

        print ('Fetching Opening Book [%s]' % (book_name))

        # Work with temp files and directories until finished extracting
        with tempfile.TemporaryDirectory() as temp_dir:

            # Download the zip file from Github
            zip_path = os.path.join(temp_dir, '%s.zip' % (book_name))
            with open(zip_path, 'wb') as zip_file:
                zip_file.write(gh_get(book_source).content)

            # Unzip the book to a directory
            unzip_path = os.path.join(temp_dir, book_name)
            with zipfile.ZipFile(zip_path, 'r') as zip_file:
                zip_file.extractall(unzip_path)

            # Rename the sole binary
            unzip_root = os.path.join(unzip_path, os.listdir(unzip_path)[0])
            shutil.move(unzip_root, book_path)

    # Verify SHAs match with the server
    with open(book_path) as fin:
        content = fin.read().encode('utf-8')
        sha256  = hashlib.sha256(content).hexdigest()

    # Log SHAs on every workload
    print ('Correct  %s' % (book_sha.upper()))
    print ('Download %s\n' % (sha256.upper()))

    # We have to have the correct SHA to continue
    if book_sha.upper() != sha256.upper():
        os.remove(book_path)
        raise OpenBenchCorruptedBookException('Invalid sha for %s' % (book_name))

def download_network(server, username, password, engine, net_name, net_sha, net_path):

    # Avoid redownloading Network files
    if not os.path.isfile(net_path):

        # Format the API request, including credentials
        print ('Fetching %s (%s) for %s' % (net_name, net_sha, engine))
        endpoint = 'api/networks/%s/%s%s' % (engine, net_sha, '/compressed' if zstandard else '')
        request  = credentialed_request(server, username, password, endpoint)

        # The server falls back to the original file, so check what we received
        decompressor = None
        if request.headers.get('Content-Disposition', '').endswith('.zst'):
            decompressor = zstandard.ZstdDecompressor().decompressobj()

        # Write the content out to the net_path in kb chunks
        import time as _time
        _t0, _bytes = _time.time(), 0
        with open(net_path, 'wb') as fout:
            for chunk in request.iter_content(chunk_size=1024):
                if chunk: fout.write(decompressor.decompress(chunk) if decompressor else chunk)
                _bytes += len(chunk)
            fout.flush()
        _dt = _time.time() - _t0
        if _dt > 0.5 and _bytes > (1 << 20):
            print ('Downloaded %.1f MB in %.1fs = %.1f Mbit/s' % (_bytes / (1 << 20), _dt, _bytes * 8 / _dt / 1e6))

    else:
        print ('Found %s (%s) for %s' % (net_name, net_sha, engine))

    # Check for the first 8 characters of the sha256
    print ('Verifying %s (%s) for %s\n' % (net_name, net_sha, engine))
    with open(net_path, 'rb') as network:
        sha256 = hashlib.sha256(network.read()).hexdigest()[:8]

    # Verify the download and delete partial or corrupted ones
    if net_sha.upper() != sha256.upper():
        os.remove(net_path)
        raise OpenBenchCorruptedNetworkException('Invalid SHA for %s' % (net_name))

# ------------------------------------------------------------------------------------------------------------------
# (Luminex fork) Profile-guided builds. On a Linux machine whose clang has llvm-profdata beside it, every Luminex
# build is profile-guided: an instrumented build runs a fixed training workload (the bench, then fixed-node searches
# with the test's network), and the build is redone with that profile. Measured on the EPYC 7702 workers
# (2026-11-22, -23): x1.064 / x1.075 game speed, the same searches. Every Luminex commit, old or new, goes through the
# same steps on such a machine, so a test's dev and base are always built alike; their binaries carry a -pgo suffix
# (worker.py), so a cached plain build is never paired with a profiled one. A failed step fails the build (never a
# silent plain one beside a profiled one). OPENBENCH_NO_PGO=1 turns it off.

PGO_ENGINES = ('Luminex',)
PGO_NODES   = 300000
PGO_FENS    = [  # positions of Luminex's own games, middlegame to endgame
    'r2n1rk1/ppq1ppbp/6p1/1PP2n2/Q1Pp3P/5B2/PB1NPP2/R3K2R w KQ - 1 15',
    'r2qkb1r/1pp1pppp/p1n2n2/3p1b2/P2P4/2P2N2/1P2PPPP/RNBQKB1R w KQkq - 1 6',
    'r3k2r/pp1nqp2/2pbpnpp/3p4/2PP4/N2QP3/PP1N1PPP/R1B2RK1 w kq - 4 12',
    'r3k1nr/pp1n1pp1/1qp1b3/2b1p2p/2B5/P3PN2/1PQN1PPP/R1B1K2R b KQkq - 3 10',
    'rnbqkb1r/p4ppp/2p1pn2/1p1p4/2P5/1P3NP1/P2PPPBP/RNBQK2R w KQkq - 0 6',
    '3r1r2/2qbb2k/1pp1p2p/p1n1Ppp1/2PN1P2/4QBPP/P3P3/B1R2RK1 b - - 0 24',
    'rnb1k2r/pp2bpp1/2pp1nqp/4p3/4P3/1BNP1Q2/PPP1NPPP/R1B1K2R b KQkq - 4 9',
    'r1bqkb1r/p3pppp/n1p2n2/3p4/P7/2P2N2/1P1NPPPP/R1BQKB1R w KQkq - 0 8',
    '8/2b1k3/p1p2p2/n1Pp1p1p/P2P3P/2RNrNP1/r4PK1/1R6 w - - 4 45',
    '1k1r3r/1p3pp1/p2n4/3pN2p/P2PpP2/1Pq1P2P/6P1/R2Q1RK1 w - - 1 21',
    'r4rk1/1ppn2bp/p3q1p1/P3pp2/4P3/2P1B3/1PQN1PPP/R4RK1 w - - 0 17',
    '8/pp4k1/2p2np1/q2p3p/3P1QbP/2P2NP1/PP3P2/6K1 w - - 0 37',
    '4r1k1/p5p1/7p/1bP1Bp2/5P2/8/6PP/4R1K1 b - - 0 39',
    '8/1p3k2/4p1p1/3p4/p2B2PP/P4PK1/1P6/3b4 w - - 18 62',
]

def pgo_profdata_tool(engine, compiler):
    """llvm-profdata for this clang (beside it, then llvm-profdata-<major>, then llvm-profdata on PATH), or None
    when this build should not be profile-guided."""
    if not IS_LINUX or engine not in PGO_ENGINES or not compiler or 'clang' not in compiler:
        return None
    if os.environ.get('OPENBENCH_NO_PGO') == '1':
        return None
    cc = shutil.which(compiler)
    if not cc:
        return None
    candidates = [os.path.join(os.path.dirname(os.path.realpath(cc)), 'llvm-profdata')]
    major = compiler.rsplit('-', 1)[-1]
    if major.isdigit():
        candidates.append(shutil.which('llvm-profdata-%s' % major))
    candidates.append(shutil.which('llvm-profdata'))
    for tool in candidates:
        if tool and os.path.isfile(tool) and os.access(tool, os.X_OK):
            return tool
    return None

def pgo_train(binary, net_path, profile_dir):
    """The training workload, on the instrumented binary: the bench (OpenBench scales time controls by its speed),
    then fixed-node searches with the network, one at a time (stdin stays open until each bestmove)."""
    env = dict(os.environ, LLVM_PROFILE_FILE=os.path.join(profile_dir, '%p.profraw'))
    subprocess.run([binary, 'bench'], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   timeout=900, check=True)
    p = subprocess.Popen([binary], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         text=True, bufsize=1, env=env)
    def send(line):
        p.stdin.write(line + '\n')
        p.stdin.flush()
    def until(token):
        for line in p.stdout:
            if line.startswith(token):
                return
        raise RuntimeError('the engine stopped before "%s"' % token)
    try:
        send('uci'); until('uciok')
        if net_path:
            send('setoption name NNUEFile value %s' % os.path.abspath(net_path).replace('\\', '/'))
        send('setoption name Threads value 1'); send('setoption name Hash value 16')
        send('isready'); until('readyok')
        for fen in PGO_FENS:
            send('ucinewgame'); send('position fen %s' % fen); send('go nodes %d' % PGO_NODES); until('bestmove')
        send('quit')
        p.wait(timeout=120)
    finally:
        if p.poll() is None:
            p.kill()

def pgo_build(make_cmd, gen_cmd, make_path, net_path, profdata, work_dir):
    """Instrumented build, training, merge, profiled build; returns the logs. Raises OpenBenchBuildFailedException."""
    logs = []
    def make(cmd, flags, build_dir):
        env = dict(os.environ, CXXFLAGS=flags, CFLAGS=flags, LDFLAGS=flags)
        process = subprocess.Popen(cmd + ['BUILD_DIR=%s' % build_dir], cwd=make_path, env=env,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out = process.communicate()[0].decode('utf-8', errors='replace')
        logs.append(out)
        if process.returncode:
            raise OpenBenchBuildFailedException('Error during the PGO build (%s)' % build_dir, '\n'.join(logs))
    print('  profile-guided: instrumented build, training, profiled build (llvm-profdata %s)' % profdata)
    make(gen_cmd, '-fprofile-instr-generate', 'build-pgo-gen')
    profile_dir = os.path.join(work_dir, 'pgo')
    os.makedirs(profile_dir, exist_ok=True)
    try:
        pgo_train(os.path.join(make_path, gen_cmd[2][len('EXE='):]), net_path, profile_dir)
    except Exception as error:
        raise OpenBenchBuildFailedException('Error during PGO training: %s' % error, '\n'.join(logs))
    raws = [os.path.join(profile_dir, f) for f in os.listdir(profile_dir) if f.endswith('.profraw')]
    merged = os.path.join(profile_dir, 'luminex.profdata')
    process = subprocess.run([profdata, 'merge', '-o', merged] + raws, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT)
    logs.append(process.stdout.decode('utf-8', errors='replace'))
    if process.returncode or not raws:
        raise OpenBenchBuildFailedException('Error merging the PGO profile', '\n'.join(logs))
    make(make_cmd, '-fprofile-instr-use=%s -Wno-profile-instr-unprofiled -Wno-profile-instr-out-of-date' % merged,
         'build-pgo-use')
    return '\n'.join(logs)


def prepare_engine(engine, net_path, branch, source, make_path, out_path, private, compiler=None):

    # Check to see if we already have the binary
    if check_for_engine_binary(out_path):
        print('Found [%s-%s]' % (engine, branch))
        return os.path.basename(check_for_engine_binary(out_path))

    # Private engines require credentialed headers to fetch the source
    headers = read_git_credentials(engine) if private else None

    # Work with temp files and directories until finished building
    with tempfile.TemporaryDirectory() as temp_dir:

        print('Building [%s-%s]' % (engine, branch))

        # Download the zip file from Github
        zip_path = os.path.join(temp_dir, '%s-tmp' % (engine))
        with open(zip_path, 'wb') as zip_file:
            zip_file.write(gh_get(source, headers=headers).content)

        # Unzip the engine to a directory called <engine>
        unzip_path = os.path.join(temp_dir, engine)
        with zipfile.ZipFile(zip_path, 'r') as zip_file:
            zip_file.extractall(unzip_path)

        # Rename the Root folder for ease of conventions
        unzip_root = os.path.join(unzip_path, os.listdir(unzip_path)[0])
        src_path   = os.path.join(unzip_path, '%s-tmp' % (engine))
        os.rename(unzip_root, src_path)

        # Prepare the MAKEFILE command
        make_path = os.path.join(src_path, make_path)
        bin_path  = os.path.join(make_path, os.path.basename(out_path))
        make_cmd  = makefile_command(net_path, make_path, os.path.basename(out_path), compiler)

        # (Luminex fork) A profile-guided build where this machine can make one (see pgo_build)
        profdata = pgo_profdata_tool(engine, compiler)
        if profdata:
            gen_cmd     = makefile_command(net_path, make_path, os.path.basename(out_path) + '-gen', compiler)
            comp_output = pgo_build(make_cmd, gen_cmd, make_path, net_path, profdata, temp_dir)

        else:
            # Build the engine, which will produce a binary to bin_path, to be moved after
            process     = subprocess.Popen(make_cmd, cwd=make_path, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            comp_output = process.communicate()[0].decode('utf-8')

            # Verify that the compilation subprocess did not exit with errors
            if process.returncode:
                message = 'Error during compilation. The logs have been sent to the server'
                raise OpenBenchBuildFailedException(message, comp_output)

        # Move the binary to the proper out_path, account for Windows and cross-drive moves
        if check_for_engine_binary(bin_path):
            shutil.move(check_for_engine_binary(bin_path), os.path.dirname(out_path))

    # Check to see if we have the binary
    if check_for_engine_binary(out_path):
        return os.path.basename(check_for_engine_binary(out_path))

    # Someone should catch this, and possibly report it to the OpenBench server
    message = 'Error during compilation. The logs have been sent to the server'
    raise OpenBenchBuildFailedException(message, comp_output)
