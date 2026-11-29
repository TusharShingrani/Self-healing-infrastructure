"""Run the live demo: ``python -m platform_healer.demo``.

Interactive (default): starts the lab and a dashboard at http://127.0.0.1:8090.
Headless: ``--scenario all`` (or a list of names) runs the guided scenarios,
prints the MAPE-K timeline for each and writes a JSON/Markdown report.
"""
import argparse
import json
import sys
from pathlib import Path

from .app import SCENARIOS, DemoApp


def report_markdown(results):
    lines = ['# Local demo run', '',
             'Real HAProxy 2.x, real replica processes and real HTTP traffic on loopback. '
             'This is local demo evidence, not EduCloud gateway evidence.', '',
             '| Scenario | Diagnosis | Detected | Repairs (outcome) | Recovered | Worst user success | Result |',
             '|---|---|---|---|---|---|---|']
    for r in results:
        actions = ', '.join(f'{a} ({o})' for a, o in r['actions']) or ('none: escalated' if r['escalated'] else 'none')
        lines.append(f'| {r["title"]} | {", ".join(r["diagnosed"]) or "-"} | '
                     f'{"-" if r["detected_s"] is None else str(r["detected_s"]) + " s"} | {actions} | '
                     f'{"-" if r["recovered_s"] is None else str(r["recovered_s"]) + " s"} | '
                     f'{r["worst_success"]:.1%} | {"pass" if r["passed"] else "FAIL"} |')
    return '\n'.join(lines) + '\n'


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--host', default='127.0.0.1', help='dashboard bind address (0.0.0.0 inside Docker)')
    parser.add_argument('--port', type=int, default=8090)
    parser.add_argument('--mode', default='auto', choices=['observe', 'assist', 'auto'])
    parser.add_argument('--memory', default=':memory:', help='SQLite file to keep learned outcomes across runs')
    parser.add_argument('--scenario', nargs='*', help='run scenarios headless: "all" or names: '
                        + ', '.join(s['name'] for s in SCENARIOS))
    parser.add_argument('--report', default='demo-report', help='report path prefix for headless runs')
    args = parser.parse_args()

    app = DemoApp(mode=args.mode, memory_path=args.memory).start()
    try:
        if args.scenario is not None:
            names = None if not args.scenario or args.scenario == ['all'] else args.scenario
            results = app.run_all(names, log=lambda text: print(text, flush=True))
            Path(args.report + '.json').write_text(json.dumps(results, indent=2))
            Path(args.report + '.md').write_text(report_markdown(results))
            print('\n' + report_markdown(results))
            print(f'Report written to {args.report}.md and {args.report}.json')
            return 0 if all(r['passed'] for r in results) else 1
        from .dashboard import serve
        print(f'Healer demo running. Open http://{args.host}:{args.port}  (Ctrl+C to stop)', flush=True)
        serve(app, args.host, args.port)
    except KeyboardInterrupt:
        pass
    finally:
        app.stop()
    return 0


if __name__ == '__main__':
    sys.exit(main())
