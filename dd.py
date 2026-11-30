#!/usr/bin/env python3
"""Minimal Datadog logs / indexed spans search CLI (Python 3.9+, stdlib only)."""
import argparse
import csv
import json
import os
import sys
import re
import hashlib
from collections import Counter, defaultdict
import fnmatch
import time
from datetime import datetime, timezone, timedelta
import urllib.request
import urllib.error
from pathlib import Path

SITES = {
    'eu': 'datadoghq.eu', 'us1': 'datadoghq.com',
    'us3': 'us3.datadoghq.com', 'us5': 'us5.datadoghq.com',
    'us2': 'us2.datadoghq.com', 'ap1': 'ap1.datadoghq.com',
    'ap2': 'ap2.datadoghq.com', 'uk1': 'uk1.datadoghq.com',
}

def endpoint(site, kind):
    domain = SITES.get(site, site)
    if not domain or '/' in domain or ':' in domain or ' ' in domain:
        raise ValueError('Site Datadog invalide')
    suffix = 'logs/events/search' if kind == 'logs' else 'spans/events/search'
    return f'https://api.{domain}/api/v2/{suffix}'

def extract(row, *paths):
    for path in paths:
        value = row
        for part in path.split('.'):
            if not isinstance(value, dict):
                value = None
                break
            value = value.get(part)
        if value is not None:
            return value
    return ''

class Budget:
    def __init__(self, maximum=80, retry_429=False):
        self.maximum = maximum
        self.count = 0
        self.retry_429 = retry_429

    def request(self, request):
        while True:
            if self.count >= self.maximum:
                raise RuntimeError(f'Budget API atteint ({self.maximum} appels) : résultats incomplets, arrêt de sécurité.')
            self.count += 1
            try:
                with urllib.request.urlopen(request, timeout=45) as response:
                    return json.load(response)
            except urllib.error.HTTPError as error:
                details = error.read().decode('utf-8', 'replace')[:1200]
                if error.code == 429:
                    remaining = error.headers.get('X-RateLimit-Reset') or error.headers.get('Retry-After')
                    try:
                        delay = max(1, int(float(remaining))) if remaining else 60
                    except ValueError:
                        delay = 60
                    if self.retry_429 and delay <= 120 and self.count < self.maximum:
                        print(f'Quota 429: nouvelle tentative dans {delay}s (appel {self.count}/{self.maximum})', file=sys.stderr)
                        time.sleep(delay)
                        continue
                    raise RuntimeError(f'HTTP 429 Datadog. Réessayer après environ {delay}s; budget {self.count}/{self.maximum}. {details}') from error
                raise RuntimeError(f'Erreur Datadog HTTP {error.code}: {details}') from error


def timestamp(item):
    a = item.get('attributes') or {}
    raw = a.get('start_timestamp') or a.get('timestamp')
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace('Z', '+00:00')).astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None


def search(kind, query, args, max_results=None, *, budget=None, start=None, end=None, auto_page=False):
    api_key = os.environ.get('DD_API_KEY')
    app_key = os.environ.get('DD_APP_KEY') or os.environ.get('DD_APPLICATION_KEY')
    if not api_key or not app_key:
        raise RuntimeError('Définir DD_API_KEY et DD_APP_KEY dans les variables d’environnement.')
    headers = {'DD-API-KEY': api_key, 'DD-APPLICATION-KEY': app_key,
               'Content-Type': 'application/json', 'Accept': 'application/json'}
    url = endpoint(args.site, kind)
    target = max_results if max_results is not None else args.limit
    budget = budget or Budget(getattr(args, 'max_requests', 80), getattr(args, 'retry_429', False))
    # Anchored bounds: unlike now-24h / now, they remain fixed across requests.
    end = end or datetime.now(timezone.utc)
    start = start or (end - parse_duration(args.last))
    floor = start.isoformat(timespec='milliseconds').replace('+00:00', 'Z')
    ceiling = end
    items, seen = [], set()
    cursor = None
    while len(items) < target:
        base = {'filter': {'query': query, 'from': floor,
                           'to': ceiling.isoformat(timespec='milliseconds').replace('+00:00', 'Z')},
                'page': {'limit': min(args.page_size, 1000, target-len(items))}, 'sort': '-timestamp'}
        if cursor:
            base['page']['cursor'] = cursor
        payload = {'data': {'type': 'search_request', 'attributes': base}} if kind == 'spans' else base
        request = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=headers, method='POST')
        body = budget.request(request)
        batch = body.get('data') or []
        for item in batch:
            ident = item.get('id') or (field(item, 'trace_id'), field(item, 'span_id'), str(timestamp(item)))
            if ident not in seen:
                seen.add(ident)
                items.append(item)
                if len(items) >= target:
                    break
        next_cursor = extract(body, 'meta.page.after', 'meta.page.cursor')
        if len(items) >= target:
            break
        if next_cursor and next_cursor != cursor:
            cursor = next_cursor
            continue
        cursor = None
        if not auto_page or len(batch) < base['page']['limit']:
            break
        # Cursor absent despite a full page: fall back to an inclusive time boundary.
        # The boundary can only advance when all items at that timestamp fit in one page.
        dates = [timestamp(item) for item in batch]
        if not dates or any(d is None for d in dates):
            raise RuntimeError('Pagination temporelle impossible (timestamp absent); résultats incomplets.')
        oldest = min(dates)
        if oldest >= ceiling:
            raise RuntimeError('Pagination bloquée : timestamps identiques; impossible de garantir l’exhaustivité.')
        ceiling = oldest
        if ceiling <= start:
            break
    return items[:target]


def parse_duration(value):
    m = re.fullmatch(r'(\d+)([smhdw])', value)
    if not m:
        raise ValueError('Durée invalide: utiliser 15m, 2h, 7d, etc.')
    return timedelta(seconds=int(m.group(1)) * {'s':1,'m':60,'h':3600,'d':86400,'w':604800}[m.group(2)])

def parse_absolute_time(value):
    """Parse ISO-8601 datetime; timestamps without timezone are interpreted as UTC."""
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError as exc:
        raise ValueError(f'Date invalide: {value!r}. Exemple: 2026-10-28T11:15:00Z') from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def brief(item, kind):
    a = item.get('attributes') or {}
    nested = a.get('attributes') or {}
    info = {
        'timestamp': a.get('timestamp', ''),
        'service': a.get('service', nested.get('service', '')),
        'status': a.get('status', nested.get('status', '')),
        'trace_id': extract(a, 'trace_id', 'traceId') or extract(nested, 'trace_id', 'traceId', 'dd.trace_id'),
        'span_id': extract(a, 'span_id', 'spanId') or extract(nested, 'span_id', 'spanId', 'dd.span_id'),
        'id': item.get('id', ''),
    }
    if kind == 'logs':
        info['message'] = a.get('message', '')
    else:
        info['name'] = a.get('name', nested.get('resource_name', ''))
        info['duration'] = a.get('duration', '')
    return {key: (json.dumps(value, ensure_ascii=False) if isinstance(value, (list, dict)) else value) for key, value in info.items()}

def display(items, kind, args):
    if args.json:
        content = json.dumps(items, ensure_ascii=False, indent=2)
        if args.json == '-':
            print(content)
        else:
            Path(args.json).write_text(content + '\n', encoding='utf-8')
            print(f'{len(items)} résultats exportés vers {args.json}', file=sys.stderr)
    if args.csv:
        rows = [brief(x, kind) for x in items]
        columns = ['timestamp', 'service', 'status', 'trace_id', 'span_id', 'id', 'message' if kind == 'logs' else 'name', *([] if kind == 'logs' else ['duration'])]
        with open(args.csv, 'w', encoding='utf-8-sig', newline='') as f:
            w = csv.DictWriter(f, fieldnames=columns, delimiter=';')
            w.writeheader()
            w.writerows(rows)
        print(f'{len(items)} résultats exportés vers {args.csv}', file=sys.stderr)
    if args.csv or args.json:
        return
    print(f'{len(items)} résultat(s) ({kind})')
    for item in items:
        row = brief(item, kind)
        print(f"{str(row['timestamp']):26.26}  {str(row['service']):24.24}  {str(row['status']):8.8}  {str(row.get('message', row.get('name', ''))).replace(chr(10), ' ')[:140]}")
        if args.verbose:
            print(json.dumps(item, ensure_ascii=False, indent=2))

def field(span, *keys):
    """Read Datadog APM span fields from top-level or nested attributes."""
    a = span.get('attributes') or {}
    nested = a.get('attributes') or {}
    for source in (a, nested, span):
        for key in keys:
            if key in source and source[key] is not None:
                return str(source[key])
    return ''


def _local_value(span, name):
    """Return structured Datadog indexed span field, including dotted custom tags."""
    attr = span.get('attributes') or {}
    custom = attr.get('custom') or {}
    if name.startswith('@'):
        key = name[1:]
        if key in custom:
            return custom[key]
        value = custom
        for part in key.split('.'):
            if not isinstance(value, dict) or part not in value:
                return None
            value = value[part]
        return value
    if name in ('service', 'env', 'status', 'operation_name', 'resource_name'):
        return attr.get(name)
    return None


def local_predicate(query):
    """Strictly support simple conjunctive Datadog tag queries, else return None.

    Unsupported grammar must trigger a server-side query, never an approximate match.
    """
    terms = query.split()
    if not terms or any(t in ('AND', 'OR', 'NOT', '(', ')') or '(' in t or ')' in t or '"' in t or '\\' in t for t in terms):
        return None
    parsed = []
    for term in terms:
        negative = term.startswith('-')
        if negative:
            term = term[1:]
        if ':' not in term:
            return None
        key, value = term.split(':', 1)
        if not key or not value or ('?' in value or '[' in value or ']' in value):
            return None
        if not key.startswith('@') and key not in ('service','env','status','operation_name','resource_name'):
            return None
        parsed.append((key,value,negative))

    def match(span):
        for key, pattern, negative in parsed:
            actual = _local_value(span,key)
            if pattern == '*':
                present = actual is not None and actual != ''
            else:
                present = actual is not None and fnmatch.fnmatchcase(str(actual).lower(),pattern.lower())
            if negative == present:
                return False
        return True
    return match


def _atomic_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2),encoding='utf-8')
    temp.replace(path)


def _save_matches(matches, args):
    if args.json:
        payload = json.dumps(matches, ensure_ascii=False, indent=2)
        if args.json == '-':
            print(payload)
        else:
            Path(args.json).write_text(payload+'\n', encoding='utf-8')
    if args.csv:
        with open(args.csv,'w',newline='',encoding='utf-8-sig') as fh:
            writer=csv.DictWriter(fh,fieldnames=['relation','trace_id','child_span_id','parent_span_ids','child_service','parent_services'],delimiter=';')
            writer.writeheader()
            for m in matches:
                writer.writerow({'relation':m['relation'],'trace_id':m['trace_id'],
                    'child_span_id':field(m['child'],'span_id','spanId'),
                    'parent_span_ids':','.join(field(x,'span_id','spanId') for x in m['parents']),
                    'child_service':field(m['child'],'service'),
                    'parent_services':','.join(field(x,'service') for x in m['parents'])})
    if not args.json and not args.csv:
        for m in matches:
            print(f"{m['relation']:10} trace={m['trace_id']} child={field(m['child'], 'span_id', 'spanId')} "
                  f"parents={','.join(field(p, 'span_id', 'spanId') for p in m['parents']) or '?'}")
            if args.verbose:
                print(json.dumps(m,ensure_ascii=False,indent=2))


def _correlate_trace(tid, seeds, all_spans, args, *, budget=None, start=None, end=None):
    """Correlate locally when filter grammar is supported; remote match otherwise."""
    strategy=args.strategy
    parent_filter=local_predicate(args.parent)
    child_filter=local_predicate(args.child)
    if parent_filter is None:
        parents=search('spans',f'trace_id:{tid} AND ({args.parent})',args,
                       max_results=args.trace_limit,budget=budget,start=start,end=end,auto_page=args.auto_page)
    else:
        parents=[x for x in all_spans if parent_filter(x)]
    if child_filter is None:
        children=search('spans',f'trace_id:{tid} AND ({args.child})',args,
                        max_results=args.trace_limit,budget=budget,start=start,end=end,auto_page=args.auto_page)
    else:
        children=[x for x in all_spans if child_filter(x)]
    # Always preserve the seed result even when a trace page is incomplete.
    if strategy=='parent-first':
        for x in seeds:
            if field(x,'span_id','spanId') not in {field(p,'span_id','spanId') for p in parents}:
                parents.append(x)
    else:
        for x in seeds:
            if field(x,'span_id','spanId') not in {field(c,'span_id','spanId') for c in children}:
                children.append(x)
    mapping={field(x,'span_id','spanId'):x for x in [*all_spans,*parents,*children] if field(x,'span_id','spanId')}
    pmap={field(x,'span_id','spanId'):x for x in parents if field(x,'span_id','spanId')}
    output=[]
    for child in children:
        relation='not_matched'; found=[]
        if args.relation=='same-trace':
            if parents:
                relation,found='confirmed',parents
        else:
            current=child
            seen_ids={field(child,'span_id','spanId')}
            while True:
                pid=field(current,'parent_id','parentId','parent_span_id','parentSpanId')
                if not pid or pid=='0':
                    if not pid:
                        relation='unknown'
                    break
                if pid in pmap:
                    relation,found='confirmed',[pmap[pid]]
                    break
                if args.relation=='parent':
                    if pid not in mapping:
                        relation='unknown'
                    break
                if pid in seen_ids or pid not in mapping:
                    relation='unknown'
                    break
                seen_ids.add(pid)
                current=mapping[pid]
        if relation=='confirmed' or (relation=='unknown' and args.include_unknown):
            output.append({'relation':relation,'trace_id':tid,'child':child,'parents':found})
    return output


def correlate(args):
    """v4: single trace retrieval + local evaluation, disk cache and resumption."""
    budget=Budget(args.max_requests,args.retry_429)
    cache_dir=Path(args.cache_dir).expanduser()
    checkpoint=Path(args.checkpoint).expanduser() if args.checkpoint else None
    signature={'parent':args.parent,'child':args.child,'strategy':args.strategy,
               'relation':args.relation,'site':args.site,'last':args.last,
               'scan_limit':args.scan_limit,'trace_limit':args.trace_limit,
               'include_unknown':args.include_unknown}
    sig=hashlib.sha256(json.dumps(signature,sort_keys=True).encode()).hexdigest()
    if args.resume:
        if checkpoint is None or not checkpoint.exists():
            raise ValueError('--resume nécessite un fichier --checkpoint déjà créé')
        saved=json.loads(checkpoint.read_text(encoding='utf-8'))
        if saved.get('signature')!=sig:
            raise ValueError('Options différentes du checkpoint : reprise refusée')
        start=datetime.fromisoformat(saved['start'])
        end=datetime.fromisoformat(saved['end'])
        groups=saved['groups']
        finished=set(saved.get('finished',[]))
        matched=saved.get('matched',[])
    else:
        end=datetime.now(timezone.utc)
        start=end-parse_duration(args.last)
        seed_query=args.parent if args.strategy=='parent-first' else args.child
        seeds=search('spans',seed_query,args,max_results=args.scan_limit,budget=budget,
                     start=start,end=end,auto_page=args.auto_page)
        groups={}
        for span in seeds:
            tid=field(span,'trace_id','traceId')
            if tid:
                groups.setdefault(tid,[]).append(span)
        finished=set(); matched=[]
    if len(groups)>args.max_traces:
        print(f'ATTENTION : {len(groups)} traces candidates; maximum {args.max_traces} par exécution.',file=sys.stderr)
    completed=0
    stopped=False
    error=None
    try:
        for tid, seed_spans in groups.items():
            if tid in finished:
                continue
            if completed>=args.max_traces or len(matched)>=args.limit:
                stopped=True
                break
            cache_key=hashlib.sha256(f'{args.site}|{tid}|{start.isoformat()}|{end.isoformat()}|{args.trace_limit}'.encode()).hexdigest()
            cache_path=cache_dir / (cache_key+'.json')
            all_spans=None
            if args.cache_ttl>0 and cache_path.exists() and (time.time()-cache_path.stat().st_mtime)<args.cache_ttl:
                try:
                    all_spans=json.loads(cache_path.read_text(encoding='utf-8'))
                except (ValueError,OSError):
                    all_spans=None
            if all_spans is None:
                all_spans=search('spans',f'trace_id:{tid}',args,max_results=args.trace_limit,
                                 budget=budget,start=start,end=end,auto_page=args.auto_page)
                if args.cache_ttl>0 and len(all_spans)<args.trace_limit:
                    _atomic_json(cache_path,all_spans)
            # Incomplete traces may not contain all relevant spans; include result only if confirmed.
            new=_correlate_trace(tid,seed_spans,all_spans,args,budget=budget,start=start,end=end)
            matched.extend(new[:max(0,args.limit-len(matched))])
            finished.add(tid)
            completed+=1
            if checkpoint:
                _atomic_json(checkpoint,{'signature':sig,'start':start.isoformat(),'end':end.isoformat(),
                    'groups':groups,'finished':sorted(finished),'matched':matched})
    except (RuntimeError,ValueError,urllib.error.URLError) as exc:
        error=exc
        stopped=True
    remaining=len(groups)-len(finished)
    print(f'Corrélation v4 ({args.strategy}): {len(groups)} traces candidates, '
          f'{completed} examinées dans cette exécution, {len(matched)} résultats, '
          f'{budget.count}/{budget.maximum} appels API, {remaining} traces restantes.',file=sys.stderr)
    if remaining or error or len(groups)>=args.scan_limit:
        print('ATTENTION : recherche potentiellement incomplète (plafond ou interruption).',file=sys.stderr)
    if checkpoint:
        _atomic_json(checkpoint,{'signature':sig,'start':start.isoformat(),'end':end.isoformat(),
            'groups':groups,'finished':sorted(finished),'matched':matched})
        if remaining:
            print(f'Reprise : relancer avec --resume --checkpoint {checkpoint}',file=sys.stderr)
    _save_matches(matched,args)
    if error:
        print(f'ATTENTION : arrêt avec résultats partiels : {error}',file=sys.stderr)
        return 2
    return 0 if not remaining else 2


# INSPECT: collect schema and aggregate statistics, never raw business attribute values.
_SAFE_LABEL = re.compile(r'^[A-Za-z0-9_./:*{}-]{1,110}$')

def _safe_label(value):
    if not isinstance(value, str) or not _SAFE_LABEL.fullmatch(value):
        return '[redacted]'
    # Avoid accidental identification if an attribute has a free-form resource value.
    if re.search(r'[0-9a-f]{12,}', value, re.I) or '@' in value:
        return '[redacted]'
    return value


def _shape(value):
    if value is None: return 'null'
    if isinstance(value, bool): return 'boolean'
    if isinstance(value, (float, int)): return 'number'
    if isinstance(value, str): return 'string'
    if isinstance(value, list): return 'array'
    if isinstance(value, dict): return 'object'
    return 'unknown'


def _walk_schema(value, prefix, counts, types, depth=0):
    if depth > 12: return
    if isinstance(value, dict):
        for key, child in value.items():
            # Keys can theoretically be user-controlled; omit suspicious/long keys.
            if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_.-]{0,95}', key):
                continue
            path = prefix + key if prefix == '@' else (prefix + '.' + key if prefix else key)
            counts[path] += 1
            types[path][_shape(child)] += 1
            if isinstance(child, dict):
                _walk_schema(child, path, counts, types, depth+1)
    # Arrays deliberately NOT traversed: could contain dynamic or PII-like keys.


def _normal_query(base, extra):
    if not extra or extra == '*': return base
    return f'{base} ({extra})' if base != '*' else extra


def inspect(args):
    budget = Budget(args.max_requests, args.retry_429)
    base = f'service:{args.services}' if args.services else '*'
    query = _normal_query(base, args.query)
    end = datetime.now(timezone.utc)
    start = end - parse_duration(args.last)
    items = search('spans', query, args, max_results=args.limit, budget=budget,
                   start=start, end=end, auto_page=args.auto_page)
    counts, types = Counter(), defaultdict(Counter)
    service_counts, operations, resources = Counter(), defaultdict(Counter), defaultdict(Counter)
    per_service_paths = defaultdict(Counter)
    by_trace = defaultdict(list)
    for span in items:
        a = span.get('attributes') or {}
        service = _safe_label(a.get('service', '[unknown]'))
        operation = _safe_label(a.get('operation_name', '[unknown]'))
        resource = _safe_label(a.get('resource_name', '[unknown]'))
        service_counts[service] += 1
        operations[service][operation] += 1
        if args.include_resources:
            resources[service][resource] += 1
        custom = a.get('custom') or {}
        local_counts=Counter()
        _walk_schema(custom, '@', local_counts, types)
        counts.update(local_counts)
        per_service_paths[service].update(local_counts)
        tid=field(span,'trace_id','traceId')
        if tid: by_trace[tid].append(span)
    edges=Counter()
    for spans in by_trace.values():
        lookup = {field(sp,'span_id','spanId'):sp for sp in spans if field(sp,'span_id','spanId')}
        for child in spans:
            parent = lookup.get(field(child,'parent_id','parentId','parent_span_id'))
            if parent:
                pa, ch = parent.get('attributes') or {}, child.get('attributes') or {}
                edges[(_safe_label(pa.get('service','[unknown]')),
                       _safe_label(pa.get('operation_name','[unknown]')),
                       _safe_label(ch.get('service','[unknown]')),
                       _safe_label(ch.get('operation_name','[unknown]')))] += 1
    report = {
        'schema_version': 1,
        'kind': 'datadog-indexed-span-schema-sample',
        'generated_utc': datetime.now(timezone.utc).isoformat(),
        'scope': {'site': args.site, 'query': query, 'window': args.last,
                  'start_utc': start.isoformat(), 'end_utc': end.isoformat()},
        'coverage': {'sampled_spans': len(items), 'requested_limit': args.limit,
                     'possibly_truncated': len(items) >= args.limit,
                     'sampled_distinct_traces': len(by_trace),
                     'api_requests': budget.count,
                     'note': 'Only sampled indexed spans; missing fields or edges do not prove absence.'},
        'privacy': {'raw_spans_included': False, 'attribute_values_included': False,
                    'trace_ids_included': False, 'span_ids_included': False,
                    'operation_and_service_labels_included': True,
                    'resources_included': args.include_resources,
                    'note': 'Inspect generated report before sharing; service and operation labels can disclose architecture.'},
        'services': [
            {'name': name, 'sample_count': n,
             'operations': [{'name': op, 'sample_count': cnt} for op,cnt in ops.most_common()],
             'attributes': [ {'path': key, 'sample_count': cnt} for key,cnt in per_service_paths[name].most_common()],
             **({'resources': [{'name': k, 'sample_count': v} for k,v in resources[name].most_common()]} if args.include_resources else {})}
             for name,n in service_counts.most_common() for ops in [operations[name]]],
        'attributes': [{'path': k, 'sample_count': n, 'observed_types': dict(types[k])}
                       for k,n in counts.most_common()],
        'observed_parent_child_edges': [
            {'parent_service':a,'parent_operation':b,'child_service':c,'child_operation':d,'sample_count':n}
            for (a,b,c,d),n in edges.most_common()],
        'notes': [
            'Only links within the sampled indexed spans are counted. No additional trace fetch performed.',
            'Datadog filter paths typically use @field.subfield. Local JSON schema paths are inferred, not necessarily faceted.',
            'A sample truncated at --limit is not exhaustive; lower the window or narrow --query.',
        ],
    }
    destination = Path(args.output).expanduser()
    _atomic_json(destination, report)
    print(f'Inspect: {len(items)} spans, {len(service_counts)} services, '
          f'{len(counts)} attributs, {len(edges)} relations observées; '
          f'{budget.count}/{budget.maximum} appels API. Rapport: {destination}', file=sys.stderr)
    if len(items) >= args.limit:
        print('ATTENTION : échantillon plafonné par --limit, inventaire non exhaustif.',file=sys.stderr)
    return 0

def main():
    parser = argparse.ArgumentParser(prog='ddog', description='Recherche dans les logs et spans indexés Datadog')
    parser.add_argument('--site', default=os.environ.get('DD_SITE', 'datadoghq.eu'), help='Datadog site (eu, us1, ou domaine complet), défaut: datadoghq.eu')
    sub = parser.add_subparsers(dest='command', required=True)
    for name in ('logs', 'spans', 'trace'):
        p = sub.add_parser(name, help='Recherche ' + name)
        p.add_argument('query', help='Requête Datadog, ou trace_id pour trace')
        p.add_argument('--last', default='24h', help='Fenêtre relative, ex. 15m, 2h, 7d (défaut 24h)')
        p.add_argument('--from', dest='from_utc', metavar='ISO_UTC', help='Début absolu ISO 8601 (UTC par défaut), à combiner avec --to')
        p.add_argument('--to', dest='to_utc', metavar='ISO_UTC', help='Fin absolue ISO 8601 (UTC par défaut), à combiner avec --from')
        p.add_argument('--limit', type=int, default=100, help='Nombre maximal de résultats (défaut 100)')
        p.add_argument('--page-size', type=int, default=100, help='Résultats par appel API (défaut 100)')
        p.add_argument('--json', nargs='?', const='-', metavar='FICHIER', help='Affiche ou exporte le JSON brut')
        p.add_argument('--csv', metavar='FICHIER', help='Exporte un CSV synthétique')
        p.add_argument('--verbose', action='store_true', help='Affiche le détail brut des événements')
    p = sub.add_parser('correlate', help='Corréler les spans enfants avec des spans parents indexés')
    p.add_argument('--parent', required=True, help='Requête Datadog sur les spans parents')
    p.add_argument('--strategy', choices=('child-first', 'parent-first'), default='child-first',
                   help='Choix du filtre initial : child-first (défaut) ou parent-first (si parent plus sélectif)')
    p.add_argument('--child', required=True, help='Requête Datadog sur les spans enfants')
    p.add_argument('--relation', choices=('ancestor', 'parent', 'same-trace'), default='ancestor',
                   help='ancestor (défaut), parent direct, ou same-trace sans lien hiérarchique')
    p.add_argument('--last', default='24h')
    p.add_argument('--limit', type=int, default=100, help='Résultats affichés/exportés')
    p.add_argument('--scan-limit', type=int, default=1000, help='Maximum de spans de la recherche initiale (parent ou enfant selon --strategy)')
    p.add_argument('--trace-limit', type=int, default=1000, help='Maximum de spans rechargés par trace')
    p.add_argument('--max-traces', type=int, default=20, help='Maximum de traces à examiner (économie API)')
    p.add_argument('--page-size', type=int, default=100)
    p.add_argument('--auto-page', action='store_true', help='Reprise temporelle si le curseur API manque')
    p.add_argument('--max-requests', type=int, default=80, help='Plafond global d’appels API (défaut 80)')
    p.add_argument('--retry-429', action='store_true', help='Attendre jusqu’à 120s sur HTTP 429 et retenter')
    p.add_argument('--include-unknown', action='store_true', help='Inclure les liens indéterminés')
    p.add_argument('--json', nargs='?', const='-', metavar='FICHIER')
    p.add_argument('--csv', metavar='FICHIER')
    p.add_argument('--verbose', action='store_true')
    p.add_argument('--checkpoint', metavar='FICHIER', help='Sauvegarde atomique de progression pour reprendre sans rescanner')
    p.add_argument('--resume', action='store_true', help='Reprendre le checkpoint avec la fenêtre de temps d’origine')
    p.add_argument('--cache-dir', default='.ddog-cache', help='Dossier cache local des traces (défaut .ddog-cache)')
    p.add_argument('--cache-ttl', type=int, default=3600, help='Validité du cache de traces en secondes (défaut 3600; 0 désactive)')
    p = sub.add_parser('inspect', help='Inventaire anonymisé des attributs, services et relations observés')
    p.add_argument('--last', default='24h', help='Fenêtre relative: 15m, 2h, 7d')
    p.add_argument('--services', default=None, help='Filtre service Datadog facultatif')
    p.add_argument('--query', default='*', help='Filtre Datadog supplémentaire sur les spans')
    p.add_argument('--limit', type=int, default=500, help='Nombre maximum de spans échantillonnés')
    p.add_argument('--page-size', type=int, default=100)
    p.add_argument('--max-requests', type=int, default=20)
    p.add_argument('--retry-429', action='store_true')
    p.add_argument('--auto-page', action='store_true')
    p.add_argument('--output', required=True, help='Chemin du rapport JSON anonymisé')
    p.add_argument('--include-resources', action='store_true',
                   help='Inclut les noms de ressources APRÈS anonymisation prudente (désactivé par défaut)')
    args = parser.parse_args()
    if args.limit < 1 or args.page_size < 1 or (args.command == 'correlate' and min(args.scan_limit, args.trace_limit, args.max_traces, args.max_requests) < 1):
        parser.error('--limit et --page-size doivent être positifs')
    try:
        start = end = None
        if args.command in ('logs', 'spans', 'trace'):
            if bool(args.from_utc) != bool(args.to_utc):
                parser.error('--from et --to doivent être fournis ensemble')
            if args.from_utc:
                start = parse_absolute_time(args.from_utc)
                end = parse_absolute_time(args.to_utc)
                if start >= end:
                    parser.error('--from doit être antérieur à --to')
        if args.command == 'inspect':
            return inspect(args)
        if args.command == 'correlate':
            return correlate(args)
        elif args.command == 'trace':
            # Best effort: only indexed/searchable spans, NOT a full trace retrieval API.
            print('Recherche des spans INDEXÉS avec trace_id (une trace complète n’est pas garantie).', file=sys.stderr)
            items = search('spans', f'trace_id:{args.query}', args, start=start, end=end)
            display(items, 'spans', args)
        else:
            items = search(args.command, args.query, args, start=start, end=end)
            display(items, args.command, args)
    except (RuntimeError, ValueError, urllib.error.URLError) as exc:
        print(f'Erreur: {exc}', file=sys.stderr)
        return 1
    return 0

if __name__ == '__main__':
    sys.exit(main())
