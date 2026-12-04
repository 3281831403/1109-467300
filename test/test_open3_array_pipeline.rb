# frozen_string_literal: true

# Local regression suite for the array-command pipeline support in Open3.
#
# The scenarios below pin the behavior that two naive rewrites of
# Open3.pipeline_run would break:
#
#   1. Resolving every segment through one uniform PATH lookup (the shared /
#      parent environment) instead of the per-segment environment hash.
#   2. Resolving relative program paths against the parent process working
#      directory instead of the spawn `chdir` of each segment.
#
# The fixture tree is built entirely inside a per-test temporary directory.
# Every executable is a small side-effect-free native fake "unpack" program
# compiled from the source embedded below; it never performs real import work.
# Two main bins each contain a same-named `unpack` with a baked self-proof
# marker, plus a parent-cwd decoy that must never be selected by correct code.

require "test/unit"
require "open3"
require "fileutils"
require "tmpdir"
require "rbconfig"

class TestOpen3ArrayPipeline < Test::Unit::TestCase
  MARK_SHARED = "GSB-PROOF-SHARED-001".freeze
  MARK_ISOLATED = "GSB-PROOF-ISOLATED-002".freeze
  MARK_PARENT_DIRECT = "GSB-PROOF-PARENT-DIRECT-003".freeze
  MARK_PARENT_BIN = "GSB-PROOF-PARENT-BIN-DECOY-004".freeze
  MARK_LEFT = "GSB-PROOF-LEFT-010".freeze
  MARK_MIDDLE_EARLY = "GSB-PROOF-MIDDLE-EARLY-011".freeze
  MARK_RIGHT = "GSB-PROOF-RIGHT-012".freeze

  # Protocol:
  #   stdout data plane  : GSB_RECEIPT lines with ordered seq= values, then GSB_RECEIPT_END
  #   last stdout (ack)  : GSB_ACK ... seqs=1,2,3 (happy) or GSB_RIGHT_ACK (drain scenario)
  #   stderr report plane: GSB_RP<TAB>category<TAB>key<TAB>value (identity/env/args/phases)
  FIXTURE_C_SOURCE = <<~'C_SOURCE'
    #include <stdio.h>
    #include <stdlib.h>
    #include <string.h>
    #include <unistd.h>
    #include <signal.h>
    #include <limits.h>
    #include <errno.h>

    #ifdef __APPLE__
    #include <mach-o/dyld.h>
    #endif

    #ifndef GSB_PROOF
    #define GSB_PROOF "GSB-UNPACK-UNKNOWN"
    #endif

    static void kv(const char *category, const char *key, const char *value) {
        fputs("GSB_RP\t", stderr);
        fputs(category, stderr);
        fputc('\t', stderr);
        fputs(key ? key : "", stderr);
        fputc('\t', stderr);
        fputs(value ? value : "", stderr);
        fputc('\n', stderr);
        fflush(stderr);
    }

    static void report_identity(int argc, char **argv) {
        char exe[PATH_MAX];
        const char *exe_rep = "unknown";
        uint32_t sz = sizeof(exe);
    #ifdef __APPLE__
        if (_NSGetExecutablePath(exe, &sz) == 0) exe_rep = exe;
    #else
        ssize_t n = readlink("/proc/self/exe", exe, sizeof(exe) - 1);
        if (n > 0) { exe[n] = '\0'; exe_rep = exe; }
    #endif
        char cwd[PATH_MAX];
        if (!getcwd(cwd, sizeof(cwd))) {
            snprintf(cwd, sizeof(cwd), "<getcwd-failed:%d>", errno);
        }

        kv("id", "proof", GSB_PROOF);
        {
            char buf[32];
            snprintf(buf, sizeof(buf), "%d", (int)getpid());
            kv("id", "pid", buf);
        }
        kv("id", "argv0", argv[0] ? argv[0] : "<null>");
        kv("id", "exe", exe_rep);
        kv("id", "cwd", cwd);
        for (int i = 1; i < argc; i++) {
            char idx[16];
            snprintf(idx, sizeof(idx), "%d", i);
            kv("arg", idx, argv[i]);
        }
        static const char *watch[] = {
            "GSB_SEGMENT", "GSB_SYNTH_KEY", "GSB_FIRST_NAME", "GSB_FIXTURE_ROLE",
            "GSB_RECEIPT_ID", "PATH", NULL
        };
        for (int i = 0; watch[i]; i++) {
            const char *v = getenv(watch[i]);
            kv("env", watch[i], v ? v : "<unset>");
        }
    }

    static int mode_sender(const char *receipt_id, int count) {
        const char *id = receipt_id ? receipt_id : "receipt";
        for (int i = 1; i <= count; i++) {
            if (printf("GSB_RECEIPT\tid=%s\tseq=%d\tproof=%s\tpayload=%s-%03d\n",
                       id, i, GSB_PROOF, id, i) < 0) {
                kv("phase", "sender-write-failed", strerror(errno));
                return 21;
            }
        }
        if (printf("GSB_RECEIPT_END\tid=%s\tcount=%d\tproof=%s\n",
                   id, count, GSB_PROOF) < 0) {
            kv("phase", "sender-end-failed", strerror(errno));
            return 22;
        }
        fflush(stdout);
        kv("phase", "sender-done", "wrote-ordered-receipt");
        return 0;
    }

    static int mode_receiver(void) {
        char line[4096];
        int expected = 1;
        int last_seq = 0;
        char chain[2048];
        chain[0] = '\0';

        while (fgets(line, sizeof(line), stdin)) {
            if (strncmp(line, "GSB_RECEIPT_END\t", 16) == 0) {
                kv("phase", "receiver-end-marker", line);
                break;
            }
            char *seqp = strstr(line, "seq=");
            if (!seqp) {
                kv("phase", "receiver-bad-line", line);
                fprintf(stdout, "GSB_ACK\tok=0\treason=missing-seq\n");
                fflush(stdout);
                return 4;
            }
            int seq = atoi(seqp + 4);
            if (seq != expected) {
                char detail[128];
                snprintf(detail, sizeof(detail), "expected=%d got=%d", expected, seq);
                kv("phase", "receiver-order-violation", detail);
                fprintf(stdout, "GSB_ACK\tok=0\treason=order\t%s\n", detail);
                fflush(stdout);
                return 5;
            }
            expected++;
            last_seq = seq;
            char tmp[16];
            snprintf(tmp, sizeof(tmp), "%s%d", chain[0] ? "," : "", seq);
            strncat(chain, tmp, sizeof(chain) - strlen(chain) - 1);
        }
        if (ferror(stdin)) {
            kv("phase", "receiver-read-error", strerror(errno));
            return 6;
        }
        fprintf(stdout, "GSB_ACK\tok=1\tcount=%d\tlast=%d\tseqs=%s\tproof=%s\n",
                last_seq, last_seq, chain[0] ? chain : "<none>", GSB_PROOF);
        fflush(stdout);
        kv("phase", "receiver-done", "validated-order");
        return 0;
    }

    static int mode_early(void) {
        kv("phase", "middle-started", "about-to-exit-early");
        return 7;
    }

    static int mode_burst(void) {
        kv("phase", "left-started", "bursting-to-pipe");
        signal(SIGPIPE, SIG_IGN);
        char chunk[1024];
        memset(chunk, 'x', sizeof(chunk));
        chunk[sizeof(chunk) - 1] = '\n';
        for (int i = 0; i < 4096; i++) {
            size_t off = 0;
            while (off < sizeof(chunk)) {
                ssize_t written = write(1, chunk + off, sizeof(chunk) - off);
                if (written < 0) {
                    kv("phase", "left-terminal-epipe", strerror(errno));
                    return 23;
                }
                off += (size_t)written;
            }
        }
        kv("phase", "left-burst-complete", "all-bytes-written");
        return 0;
    }

    static int mode_consumer(void) {
        char line[4096];
        long received = 0;
        int last_seq = 0;
        while (fgets(line, sizeof(line), stdin)) {
            received++;
            char *seqp = strstr(line, "seq=");
            if (seqp) last_seq = atoi(seqp + 4);
        }
        fprintf(stdout, "GSB_RIGHT_ACK\treceived=%ld\tlast_seq=%d\tproof=%s\n",
                received, last_seq, GSB_PROOF);
        fflush(stdout);
        kv("phase", "right-done", "drained-stdin-to-eof");
        return 0;
    }

    static int mode_decoy(void) {
        kv("phase", "decoy-ran", "parent-cwd-decoy-fixture");
        return 0;
    }

    int main(int argc, char **argv) {
        const char *mode = "decoy";
        const char *receipt_id = getenv("GSB_RECEIPT_ID");
        int count = 3;
        for (int i = 1; i < argc; i++) {
            if (strncmp(argv[i], "--mode=", 7) == 0) {
                mode = argv[i] + 7;
            } else if (strncmp(argv[i], "--receipt-id=", 13) == 0) {
                receipt_id = argv[i] + 13;
            } else if (strncmp(argv[i], "--count=", 8) == 0) {
                count = atoi(argv[i] + 8);
            }
        }
        report_identity(argc, argv);

        if (strcmp(mode, "sender") == 0) return mode_sender(receipt_id, count);
        if (strcmp(mode, "receiver") == 0) return mode_receiver();
        if (strcmp(mode, "early") == 0) return mode_early();
        if (strcmp(mode, "burst") == 0) return mode_burst();
        if (strcmp(mode, "consumer") == 0) return mode_consumer();
        if (strcmp(mode, "decoy") == 0) return mode_decoy();

        kv("phase", "unknown-mode", mode);
        return 9;
    }
  C_SOURCE

  def setup
    @saved_pwd = Dir.pwd
    @saved_path = ENV["PATH"]
    @root = Dir.mktmpdir("gsb-open3-array-")
    build_fixtures(@root)
  end

  def teardown
    Dir.chdir(@saved_pwd) if @saved_pwd && Dir.exist?(@saved_pwd)
    ENV["PATH"] = @saved_path if @saved_path
    Thread.list.grep(Process::Waiter).each { |thread| thread.join(1) }
    FileUtils.rm_rf(@root) if @root && Dir.exist?(@root)
  end

  # Two relative bins with same-named `unpack`, parent-cwd decoys, and the
  # three error-scenario binaries. Every binary is a distinct compiled fixture
  # with its own baked proof marker.
  def build_fixtures(root)
    compiler = resolve_c_compiler
    raise "no C compiler (cc/clang) available to build the temp fake unpack fixtures" unless compiler

    source = File.join(root, "gsb_unpack.c")
    File.write(source, FIXTURE_C_SOURCE)

    specs = [
      ["shared/bin/unpack", MARK_SHARED],
      ["isolated/bin/unpack", MARK_ISOLATED],
      ["parent-cwd/unpack", MARK_PARENT_DIRECT],
      ["parent-cwd/bin/unpack", MARK_PARENT_BIN],
      ["error/left", MARK_LEFT],
      ["error/middle", MARK_MIDDLE_EARLY],
      ["error/right", MARK_RIGHT],
    ]
    specs.each do |relative, marker|
      output = File.join(root, relative)
      FileUtils.mkdir_p(File.dirname(output))
      _stdout, stderr, status = Open3.capture3(
        compiler, "-O2", "-Wall", "-o", output, source,
        %(-DGSB_PROOF="#{marker}")
      )
      unless status.success? && File.executable?(output)
        raise "failed to compile fixture #{relative}: #{stderr}"
      end
      File.chmod(0o755, output)
    end
  end

  def resolve_c_compiler
    return ENV["CC"] if ENV["CC"] && !ENV["CC"].empty? && File.executable?(ENV["CC"])
    return "/usr/bin/cc" if File.executable?("/usr/bin/cc")
    ["cc", "clang"].each do |name|
      path = ENV["PATH"].split(File::PATH_SEPARATOR).map { |dir| File.join(dir, name) }
                       .find { |candidate| File.executable?(candidate) }
      return path if path
    end
    nil
  end

  def shared_root = File.join(@root, "shared")
  def shared_bin = File.join(shared_root, "bin")
  def isolated_root = File.join(@root, "isolated")
  def isolated_bin = File.join(isolated_root, "bin")
  def parent_cwd = File.join(@root, "parent-cwd")
  def left_bin = File.join(@root, "error", "left")
  def middle_early_bin = File.join(@root, "error", "middle")
  def right_bin = File.join(@root, "error", "right")

  def with_parent_working_dir
    FileUtils.mkdir_p(parent_cwd)
    Dir.chdir(parent_cwd) { yield }
  ensure
    Dir.chdir(@saved_pwd)
  end

  def start_reader(io)
    thread = Thread.new { io.read }
    thread.report_on_exception = false
    thread
  end

  def finish_reader(thread, seconds: 20, label: "reader")
    unless thread.join(seconds)
      raise "#{label} did not reach EOF within #{seconds}s; a read end would block forever"
    end
    thread.value
  end

  def parse_report(text)
    identity = {}
    args = {}
    env = {}
    phases = []
    text.each_line do |line|
      fields = line.rstrip.split("\t", 4)
      next unless fields[0] == "GSB_RP" && fields.length == 4

      category, key, value = fields[1], fields[2], fields[3]
      case category
      when "id" then identity[key] = value
      when "arg" then args[key.to_i] = value
      when "env" then env[key] = value
      when "phase" then phases << [key, value]
      end
    end
    { id: identity, args: args, env: env, phases: phases }
  end

  def assert_identity(report, proof:, executable:, directory:, invocation:,
                      env_expect: {}, args_expect: {})
    identity = report[:id]
    assert_equal proof, identity["proof"],
                 "baked self-proof marker mismatch; the wrong fixture executable was launched"

    reported_exe = File.expand_path(identity["exe"].to_s, identity["cwd"].to_s)
    assert_equal File.realpath(executable), File.realpath(reported_exe),
                 "executable file mismatch: child reported exe=#{identity["exe"].inspect} " \
                 "cwd=#{identity["cwd"].inspect}"

    assert_equal File.realpath(directory), File.realpath(identity["cwd"].to_s),
                 "child working directory mismatch"

    assert_equal invocation, identity["argv0"],
                 "program invocation name (argv[0]/display name) mismatch"
    assert(identity["pid"].to_i.positive?, "child did not report a pid")

    env_expect.each do |key, expected|
      assert_equal expected, report[:env][key],
                   "received environment key #{key} mismatch; env=#{report[:env].inspect}"
    end
    args_expect.each do |index, expected|
      assert_equal expected, report[:args][index],
                   "received argument ##{index} mismatch; args=#{report[:args].inspect}"
    end
  end

  def assert_receipt_exchange(ack_text, receiver_report, receipt_id, sender_proof, receiver_proof)
    expected_ack = "GSB_ACK\tok=1\tcount=3\tlast=3\tseqs=1,2,3\tproof=#{receiver_proof}"
    assert(ack_text.include?(expected_ack),
           "ordered receipt acknowledgement mismatch: #{ack_text.inspect}")

    end_marker = receiver_report[:phases].find { |name, _detail| name == "receiver-end-marker" }
    assert_not_nil(end_marker, "receiver never saw the GSB_RECEIPT_END marker over the real pipe")
    assert(end_marker[1].include?("proof=#{sender_proof}"),
           "receiver did not observe the sender's fixture proof through the pipe: #{end_marker[1].inspect}")

    assert(receiver_report[:phases].any? { |name, _| name == "receiver-done" },
           "receiver did not finish order validation: #{receiver_report[:phases].inspect}")
  end

  def close_quietly(*ios)
    ios.each { |io| io.close rescue nil if io.respond_to?(:closed?) && !io.closed? }
  end

  def open_fd_set
    fd_dir = ["/proc/self/fd", "/dev/fd"].find { |dir| File.directory?(dir) }
    return nil unless fd_dir
    Dir.open(fd_dir) { |dir| dir.children(&:to_i).sort - [dir.fileno] }
  end

  # The combined scenario: segment 1 is the shared-config fixture (bare
  # `unpack` found through the shared ambient PATH and the pipeline-level
  # `chdir`); segment 2 is the independent-config fixture using
  # `[program, display_name]`, its own replaced PATH environment and its own
  # `chdir`, with the display name borrowed from segment 1.
  #
  # A uniform-PATH rewrite launches the isolated segment as the shared
  # fixture (the only name on the shared PATH). A parent-cwd rewrite launches
  # the `parent-cwd/unpack` decoy. Either way the per-end proof/path/cwd/env
  # assertions below fail even though the pipeline exits successfully.
  def test_combined_shared_and_replaced_configs_launch_distinct_fixtures
    receipt_id = "GSB-RECEIPT-COMBINED-#{Process.pid}"
    first_name = "unpack"
    shared_path = "#{shared_bin}#{File::PATH_SEPARATOR}/usr/bin:/bin"

    with_parent_working_dir do
      ENV["PATH"] = shared_path

      shared_err_r, shared_err_w = IO.pipe
      isolated_err_r, isolated_err_w = IO.pipe
      ack_r, ack_w = IO.pipe
      shared_reader = start_reader(shared_err_r)
      isolated_reader = start_reader(isolated_err_r)
      ack_reader = start_reader(ack_r)

      begin
        shared_env = {
          "GSB_SEGMENT" => "shared-sender",
          "GSB_FIXTURE_ROLE" => "first/shared-config",
          "GSB_SYNTH_KEY" => "synth-shared-combined",
          "GSB_RECEIPT_ID" => receipt_id,
        }
        isolated_env = {
          "PATH" => isolated_bin,
          "GSB_SEGMENT" => "isolated-receiver",
          "GSB_FIXTURE_ROLE" => "second/independent-config",
          "GSB_SYNTH_KEY" => "synth-isolated-combined",
          "GSB_FIRST_NAME" => first_name,
          "GSB_RECEIPT_ID" => receipt_id,
        }

        shared_segment = [
          shared_env,
          first_name,
          "--mode=sender",
          "--receipt-id=#{receipt_id}",
          { err: shared_err_w },
        ]
        isolated_segment = [
          isolated_env,
          [first_name, first_name],
          "--mode=receiver",
          "--receipt-id=#{receipt_id}",
          { chdir: isolated_root, err: isolated_err_w },
        ]

        statuses = Open3.pipeline(
          shared_segment,
          isolated_segment,
          chdir: shared_root,
          out: ack_w
        )
        assert_equal(2, statuses.length, "expected one status per segment")
        assert(statuses.all?(&:success?), "pipeline did not succeed: #{statuses.inspect}")
      ensure
        close_quietly(shared_err_w, isolated_err_w, ack_w)
      end

      shared_report_text = finish_reader(shared_reader, label: "shared stderr report")
      isolated_report_text = finish_reader(isolated_reader, label: "isolated stderr report")
      ack_text = finish_reader(ack_reader, label: "last stdout receipt ack")
      close_quietly(shared_err_r, isolated_err_r, ack_r)

      shared_report = parse_report(shared_report_text)
      isolated_report = parse_report(isolated_report_text)

      assert_identity(
        shared_report,
        proof: MARK_SHARED,
        executable: File.join(shared_bin, "unpack"),
        directory: shared_root,
        invocation: first_name,
        env_expect: {
          "GSB_SEGMENT" => "shared-sender",
          "GSB_FIXTURE_ROLE" => "first/shared-config",
          "GSB_SYNTH_KEY" => "synth-shared-combined",
          "GSB_RECEIPT_ID" => receipt_id,
          "PATH" => shared_path,
        },
        args_expect: { 1 => "--mode=sender", 2 => "--receipt-id=#{receipt_id}" }
      )

      assert_identity(
        isolated_report,
        proof: MARK_ISOLATED,
        executable: File.join(isolated_bin, "unpack"),
        directory: isolated_root,
        invocation: first_name,
        env_expect: {
          "PATH" => isolated_bin,
          "GSB_SEGMENT" => "isolated-receiver",
          "GSB_FIXTURE_ROLE" => "second/independent-config",
          "GSB_SYNTH_KEY" => "synth-isolated-combined",
          "GSB_FIRST_NAME" => first_name,
          "GSB_RECEIPT_ID" => receipt_id,
        },
        args_expect: { 1 => "--mode=receiver", 2 => "--receipt-id=#{receipt_id}" }
      )

      # The borrowed display name is the first segment's invocation name, and
      # both ends report it independently even though only the second uses the
      # [program, display_name] spawn array form.
      assert_equal(shared_report[:id]["argv0"], isolated_report[:id]["argv0"],
                   "second segment display name must equal the first segment name")

      assert_receipt_exchange(ack_text, isolated_report, receipt_id, MARK_SHARED, MARK_ISOLATED)
    end
  end

  # Same combined pipeline but both commands are relative `bin/unpack` paths,
  # so correct resolution depends on each segment's own spawn `chdir`
  # (pipeline-level shared chdir for segment 1, per-segment override for
  # segment 2). A rewrite that expands relative commands against the parent
  # process working directory launches the parent-cwd/bin/unpack decoy.
  def test_relative_commands_resolve_through_each_segment_chdir
    receipt_id = "GSB-RECEIPT-RELATIVE-#{Process.pid}"
    relative_name = "bin/unpack"
    shared_path = "#{shared_bin}#{File::PATH_SEPARATOR}/usr/bin:/bin"

    with_parent_working_dir do
      FileUtils.mkdir_p(File.join(parent_cwd, "bin"))
      ENV["PATH"] = shared_path

      shared_err_r, shared_err_w = IO.pipe
      isolated_err_r, isolated_err_w = IO.pipe
      ack_r, ack_w = IO.pipe
      shared_reader = start_reader(shared_err_r)
      isolated_reader = start_reader(isolated_err_r)
      ack_reader = start_reader(ack_r)

      begin
        shared_env = {
          "GSB_SEGMENT" => "shared-relative-sender",
          "GSB_SYNTH_KEY" => "synth-shared-relative",
          "GSB_RECEIPT_ID" => receipt_id,
        }
        isolated_env = {
          "PATH" => isolated_bin,
          "GSB_SEGMENT" => "isolated-relative-receiver",
          "GSB_SYNTH_KEY" => "synth-isolated-relative",
          "GSB_FIRST_NAME" => relative_name,
          "GSB_RECEIPT_ID" => receipt_id,
        }

        shared_segment = [
          shared_env,
          relative_name,
          "--mode=sender",
          "--receipt-id=#{receipt_id}",
          { err: shared_err_w },
        ]
        isolated_segment = [
          isolated_env,
          [relative_name, relative_name],
          "--mode=receiver",
          "--receipt-id=#{receipt_id}",
          { chdir: isolated_root, err: isolated_err_w },
        ]

        statuses = Open3.pipeline(
          shared_segment,
          isolated_segment,
          chdir: shared_root,
          out: ack_w
        )
        assert(statuses.all?(&:success?), "relative pipeline failed: #{statuses.inspect}")
      ensure
        close_quietly(shared_err_w, isolated_err_w, ack_w)
      end

      shared_report = parse_report(finish_reader(shared_reader, label: "shared relative report"))
      isolated_report = parse_report(finish_reader(isolated_reader, label: "isolated relative report"))
      ack_text = finish_reader(ack_reader, label: "relative ack")
      close_quietly(shared_err_r, isolated_err_r, ack_r)

      assert_identity(
        shared_report,
        proof: MARK_SHARED,
        executable: File.join(shared_bin, "unpack"),
        directory: shared_root,
        invocation: relative_name,
        env_expect: { "GSB_SYNTH_KEY" => "synth-shared-relative", "PATH" => shared_path },
        args_expect: { 1 => "--mode=sender" }
      )
      assert_identity(
        isolated_report,
        proof: MARK_ISOLATED,
        executable: File.join(isolated_bin, "unpack"),
        directory: isolated_root,
        invocation: relative_name,
        env_expect: { "PATH" => isolated_bin, "GSB_SYNTH_KEY" => "synth-isolated-relative" },
        args_expect: { 1 => "--mode=receiver" }
      )
      assert_equal(shared_report[:id]["argv0"], isolated_report[:id]["argv0"])
      assert_receipt_exchange(ack_text, isolated_report, receipt_id, MARK_SHARED, MARK_ISOLATED)
    end
  end

  # Middle segment spawns successfully but exits early (status 7) without
  # reading its input. The already-started left producer must reach its broken
  # pipe terminal state, the downstream consumer must observe EOF on the pipe
  # and finish, and the parent's read end of the last pipeline pipe must reach
  # EOF within a finite deadline (the regression that would hang `read`).
  def test_pipeline_middle_exits_early_verifies_states_and_pipe_eof
    left_err_r, left_err_w = IO.pipe
    middle_err_r, middle_err_w = IO.pipe
    right_err_r, right_err_w = IO.pipe
    left_reader = start_reader(left_err_r)
    middle_reader = start_reader(middle_err_r)
    right_reader = start_reader(right_err_r)
    last_out_reader = nil
    first_stdin = last_stdout = wait_threads = nil

    begin
      left_segment = [left_bin, "--mode=burst", { err: left_err_w }]
      middle_segment = [middle_early_bin, "--mode=early", { err: middle_err_w }]
      right_segment = [right_bin, "--mode=consumer", { err: right_err_w }]

      first_stdin, last_stdout, wait_threads = Open3.pipeline_rw(
        left_segment, middle_segment, right_segment
      )
      last_out_reader = start_reader(last_stdout)
      close_quietly(first_stdin)

      # Bounded wait for the parent-side last read end to close (EOF).
      last_output = finish_reader(last_out_reader, seconds: 20, label: "last_stdout")
      assert(last_stdout.eof?, "last_stdout did not reach EOF after downstream exited")
      assert(last_output.include?("GSB_RIGHT_ACK\treceived=0"),
             "consumer should observe immediate EOF from the early-exiting middle: #{last_output.inspect}")

      close_quietly(left_err_w, middle_err_w, right_err_w)
      left_report = parse_report(finish_reader(left_reader, label: "left report"))
      middle_report = parse_report(finish_reader(middle_reader, label: "middle report"))
      right_report = parse_report(finish_reader(right_reader, label: "right report"))

      assert_equal MARK_MIDDLE_EARLY, middle_report[:id]["proof"]
      assert(middle_report[:phases].any? { |name, _| name == "middle-started" },
             "middle segment must have started before exiting: #{middle_report[:phases].inspect}")

      assert_equal MARK_LEFT, left_report[:id]["proof"]
      assert(left_report[:phases].any? { |name, _| name == "left-started" },
             "left segment must have started: #{left_report[:phases].inspect}")
      epipe = left_report[:phases].find { |name, _| name == "left-terminal-epipe" }
      assert_not_nil(epipe, "already-started left phase must record its broken-pipe terminal state")
      assert(epipe[1].include?("Broken pipe"), "expected EPIPE detail, got #{epipe[1].inspect}")

      assert_equal MARK_RIGHT, right_report[:id]["proof"]
      assert(right_report[:phases].any? { |name, _| name == "right-done" },
             "right consumer must drain to EOF and finish: #{right_report[:phases].inspect}")

      wait_threads.each_with_index do |waiter, index|
        assert(waiter.join(20), "wait thread #{index} pid=#{waiter.pid} did not terminate in time")
      end
      exit_codes = wait_threads.map { |waiter| waiter.value.exitstatus }
      assert_equal [23, 7, 0], exit_codes,
                   "terminal exit forms for [left(epipe-handled), middle(early), right(ok)]"
      assert_equal 7, wait_threads[1].value.exitstatus, "middle abnormal exit form must be status 7"
    ensure
      close_quietly(first_stdin, last_stdout, left_err_r, left_err_w,
                    middle_err_r, middle_err_w, right_err_r, right_err_w)
      (wait_threads || []).each do |waiter|
        if waiter.alive?
          Process.kill("KILL", waiter.pid) rescue nil
          waiter.join(2)
        end
      end
    end
  end

  # The middle segment cannot be spawned at all. The public entry must raise
  # Errno::ENOENT with the missing program named; the first segment, which
  # was already spawned, must still reach its broken-pipe terminal state via
  # its detached wait thread; and the parent-side pipeline pipe ends must be
  # closed (observed both by the left fixture's EPIPE and by an FD snapshot).
  def test_pipeline_missing_middle_raises_enoent_and_reaps_started_phase
    fd_before = open_fd_set
    left_err_r, left_err_w = IO.pipe
    left_reader = start_reader(left_err_r)
    missing_program = File.join(@root, "gsb-no-such-middle-unpack-#{Process.pid}")
    new_threads_before = Thread.list

    raised = nil
    begin
      Open3.pipeline(
        [left_bin, "--mode=burst", { err: left_err_w }],
        [missing_program],
        [right_bin, "--mode=consumer"]
      )
    rescue Errno::ENOENT => error
      raised = error
    end

    assert_not_nil(raised, "Open3.pipeline must raise Errno::ENOENT when a middle segment is missing")
    assert(raised.message.include?(missing_program),
           "exception form should name the unfindable program #{missing_program.inspect}: " \
           "#{raised.message.inspect}")

    # The first segment was already spawned and Process.detach'ed before the
    # middle failure. Grab its waiter immediately and retain the reference:
    # a reaped Waiter can disappear from Thread.list before the report handshake.
    started_waiters = (Thread.list - new_threads_before).grep(Process::Waiter)
    assert_equal 1, started_waiters.length,
                 "only the already-started first segment should have a detach waiter, got " \
                 "#{started_waiters.map(&:pid).inspect}"

    # Parent releases its report write-end copy; the already-started left
    # fixture exits quickly after its stdout pipe loses all readers.
    close_quietly(left_err_w)
    left_report = parse_report(finish_reader(left_reader, seconds: 20, label: "started left report"))
    close_quietly(left_err_r)

    assert_equal MARK_LEFT, left_report[:id]["proof"]
    assert(left_report[:phases].any? { |name, _| name == "left-started" },
           "the first segment had already started: #{left_report[:phases].inspect}")
    epipe = left_report[:phases].find { |name, _| name == "left-terminal-epipe" }
    assert_not_nil(epipe, "started phase must observe closure of all parent/next pipe read ends")
    assert(epipe[1].include?("Broken pipe"), "expected broken-pipe terminal detail: #{epipe[1].inspect}")

    started_waiters.each do |thread|
      assert(thread.join(20), "started phase waiter pid=#{thread.pid} did not terminate in time")
    end
    terminal_states = started_waiters.map do |thread|
      status = thread.value
      [thread.pid, status&.exitstatus, status&.signaled? && status&.termsig]
    end
    assert(terminal_states.any? { |_pid, code, _signal| code == 23 },
           "already-started first phase terminal state not reaped: #{terminal_states.inspect}")

    GC.start rescue nil
    fd_after = open_fd_set
    assert_equal(fd_before, fd_after,
                 "spawn-failure path leaked parent-side pipe FDs: " \
                 "before=#{fd_before.inspect} after=#{fd_after.inspect}")
  ensure
    close_quietly(left_err_r, left_err_w)
    left_reader&.join(2)
    started_waiters&.each { |thread| thread.join(2) }
    Thread.list.grep(Process::Waiter).each { |thread| thread.join(2) }
  end

  # The ordinary successful array pipeline must keep working through the
  # public Open3.pipeline entry (no fixture involvement, plain Ruby commands).
  def test_public_pipeline_entry_still_runs_successful_array_commands
    out_r, out_w = IO.pipe
    begin
      statuses = Open3.pipeline(
        [RbConfig.ruby, "-e", "STDOUT.print('receipt-')"],
        [RbConfig.ruby, "-e", "STDOUT.print(STDIN.read + 'ok')"],
        out: out_w
      )
      out_w.close
      assert_equal "receipt-ok", out_r.read
      assert_equal 2, statuses.length
      assert(statuses.all?(&:success?), "public pipeline statuses: #{statuses.inspect}")
    ensure
      close_quietly(out_r, out_w)
    end
  end
end
