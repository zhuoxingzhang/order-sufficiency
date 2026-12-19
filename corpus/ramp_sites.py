"""How much of GitLab and Sentry would have to change if the 76 templates that need only order ran as RAMP
transactions instead of in write order (Section 6.3).

usage: python -I ramp_sites.py SENTRY_SRC GITLAB_SRC OUT_JSON
  SENTRY_SRC   src/sentry of the Sentry checkout at commit 13ccaecc
  GITLAB_SRC   checkout of gitlab-org/gitlab at commit 9d4cbde6 (app, ee/app, lib, ee/lib and db/docs are read)

Tables: every table of which one of these templates writes a row, parents and children, cascades included
(out/templates.csv).  A RAMP transaction keeps versions and metadata in each of them.
Query sites: every place in the code, without tests, migrations, previews and seeders, that starts a read on the model class of such a
table through the object-relational mapper: Model.objects.filter(...) in Sentry, Model.where(...) or a scope of the
model in GitLab.  Creations, and chains that end in an update or a deletion, do not count.  Reads through associations
(project.issues), raw SQL and remote calls do not count either, so the numbers are lower bounds.
"""
import ast, collections, csv, json, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))

# ---------------------------------------------------------------- Sentry: the models whose rows a template writes
SENTRY = {
    'R01': 'OrganizationSlugReservation Organization OrganizationMember OrganizationMemberTeam OrganizationMapping',
    'R04': 'Organization OrganizationMapping NotificationSettingOption NotificationSettingProvider <Organization',
    'R05': 'OrganizationMember OrganizationMemberMapping', 'R07': 'OrganizationMember OrganizationMemberMapping Identity',
    'R08': 'ProjectKey ProjectKeyMapping', 'R09': 'ProjectKey ProjectKeyMapping',
    'R10': 'OrganizationAvatar OrganizationAvatarReplica', 'R12': 'OrganizationAvatar OrganizationAvatarReplica',
    'R13': 'Team NotificationSettingOption NotificationSettingProvider',
    'R14': 'Project NotificationSettingOption NotificationSettingProvider UserOption OrgAuthToken',
    'R15': 'ExternalActor NotificationSettingProvider', 'R16': 'AuditLogEntry', 'R18': 'User <User',
    'R19': 'AuthProvider AuthProviderReplica', 'R21': 'AuthProvider AuthProviderReplica AuthIdentityReplica',
    'R22': 'AuthIdentity AuthIdentityReplica', 'R24': 'AuthIdentity AuthIdentityReplica',
    'R25': 'ApiKey ApiKeyReplica', 'R27': 'ApiKey ApiKeyReplica', 'R28': 'ApiToken ApiTokenReplica', 'R30': 'ApiToken ApiTokenReplica',
    'R31': 'OrgAuthToken OrgAuthTokenReplica', 'R33': 'OrgAuthToken OrgAuthTokenReplica',
    'R35': 'SentryApp Action AlertRuleTriggerAction NotificationAction', 'R36': 'SentryAppInstallation Action ServiceHook',
    'R37': 'Integration Action AlertRuleTriggerAction ExternalActor ExternalIssue NotificationAction',
    'R38': 'OrganizationIntegration Repository ProjectCodeOwners RepositoryProjectPathConfig ProjectRepository ProjectOption',
    'R39': 'ApiApplication ApiTokenReplica ServiceHook', 'R40': 'AuthProvider OrganizationMember Team', 'R41': 'AuthIdentity OrganizationMember',
    'R42': 'OrganizationIntegration FeatureAdoption OrganizationOnboardingTask', 'D01': 'User OrganizationMember',
    'D02': 'User AuthIdentity OrganizationMember', 'D03': 'AuthIdentity OrganizationMember', 'D05': 'OrganizationMember AuditLogEntry FeatureAdoption',
    'D06': 'OrganizationMember Organization AuditLogEntry User', 'D08': 'OrganizationMember UserOption AuditLogEntry',
    'D10': 'Organization AuthProvider AuthIdentity OrganizationMember', 'D12': 'AuthProvider AuthIdentity User OrganizationMember',
    'D13': 'AuthProvider AuditLogEntry FeatureAdoption', 'D15': 'Identity ExternalActor', 'D16': 'ExternalActor NotificationSettingProvider',
    'D17': 'SentryAppInstallation ServiceHook', 'D18': 'Integration Repository', 'D19': 'Integration Repository', 'D20': 'Integration Repository',
    'D21': 'Integration Repository', 'D23': 'OrganizationMember ApiToken OrganizationMemberMapping Identity UserOption User'}
# GitLab: the tables of the exempted transactions; those of the cascades are in the text of templates.csv
GITLAB = {'G01': 'uploads', 'G02': 'users namespaces', 'G03': 'namespaces routes redirect_routes',
          'G04': 'users user_details user_preferences emails identities members', 'G05': 'organizations organization_users',
          'G06': 'projects routes redirect_routes', 'G07': 'uploads', 'G08': 'uploads upload_states', 'G09': '',
          'G10': 'users members notification_settings events projects', 'G11': 'identities members'}


def templates(app):
    return {r['template']: r for r in csv.DictReader(open(os.path.join(HERE, 'out', 'templates.csv'), encoding='utf-8'))
            if r['application'] == app and r['label'] == 'need only order'}


# ---------------------------------------------------------------- Sentry
# methods of the managers that write (set_value, insert_starred_query, ...) or read nothing (none)
WRITE = re.compile(r'(a?create|bulk_(create|update|record)|get_or_create|insert_|set_value|unset_|record|assign|deassign|subscribe|link_|update|delete|_raw_delete'
                   r'|reorder_|unfavorite|clear_|uncache|reload_cache|none$)')


def sentry(src):
    data = json.load(open(os.path.join(HERE, 'out', 'sentry_models.json'), encoding='utf-8'))
    table = {m['name']: m['db_table'] for m in data['models']}
    tpl, models = templates('Sentry'), set()
    assert set(tpl) == set(SENTRY), set(tpl) ^ set(SENTRY)
    for names in SENTRY.values():
        for n in names.split():
            if n[0] == '<':                                  # the children that a cascade across the databases reaches
                models |= {e['child'] for e in data['edges'] if e['target'] == n[1:] and e['kind'] == 'hcfk' and e['child_silo'] != e['target_silo']}
            else:
                models.add(n)
    assert models <= set(table), models - set(table)
    sites = []
    for d, _, fs in os.walk(src):
        rel = os.path.relpath(d, src).replace(os.sep, '/')
        if re.search(r'(^|/)(migrations|testutils|tests?)(/|$)', rel):
            continue
        for f in fs:
            if not f.endswith('.py') or f.startswith('test_'):
                continue
            text = open(os.path.join(d, f), encoding='utf-8').read()
            tree = ast.parse(re.sub(r'(?m)^(class \w+)\[.*\](?=[(:])', r'\1', text))      # type parameters, whose defaults need Python 3.13
            up = {c: p for p in ast.walk(tree) for c in ast.iter_child_nodes(p)}
            for x in ast.walk(tree):
                if isinstance(x, ast.Attribute) and x.attr.startswith('objects') and isinstance(x.value, ast.Name) and x.value.id in models:
                    chain, y = [], x                         # the methods called on the manager, in their order
                    while True:
                        p = up.get(y)
                        if isinstance(p, ast.Attribute) and p.value is y:
                            chain.append(p.attr)
                        elif not (isinstance(p, ast.Call) and p.func is y):
                            break
                        y = p
                    if chain and not any(WRITE.match(c) for c in chain):
                        sites.append(('Sentry', x.value.id, f'{rel}/{f}', x.lineno, '.'.join(chain)))
    return {table[m] or m: [m] for m in models}, sites


# ---------------------------------------------------------------- GitLab
READ = ('where', 'find', 'find_by', r'find_by_\w+!?', 'find_by!', 'find_each', 'find_in_batches', 'in_batches', 'each_batch', 'joins', 'left_joins',
        'left_outer_joins', 'includes', 'preload', 'eager_load', 'select', 'pluck', 'pick', r'exists\?', 'count', 'sum', 'maximum', 'minimum', 'average',
        'order', 'reorder', 'limit', 'all', 'first', 'last', 'take', 'group', 'from', 'unscoped', 'ids', 'id_in', 'id_not_in', 'primary_key_in', 'distinct',
        r'any\?', r'none\?', 'with', 'rewhere', 'iid_in')
RWRITE = re.compile(r'\.\s*(delete_all|destroy_all|update_all|insert_all!?|upsert_all|touch_all|delete_by|destroy_by|create!?|find_or_create_by!?|create_or_find_by!?|find_or_initialize_by)\b')


def underscore(seg):
    return re.sub(r'(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])', '_', seg).lower()


def docs(src):
    """table -> classes, from db/docs"""
    out, name = {}, None
    files = [os.path.join(src, 'db', 'docs', f) for f in sorted(os.listdir(os.path.join(src, 'db', 'docs'))) if f.endswith('.yml')]
    for p in files:
        on = False
        for line in open(p, encoding='utf-8'):
            if line.startswith(('table_name:', 'view_name:')):
                name = line.split(':', 1)[1].strip().strip('\'"')
                out[name] = []
            on = line.startswith('classes:') or on and line.lstrip().startswith('- ')
            if on and line.lstrip().startswith('- '):
                out[name].append(line.lstrip()[2:].strip().strip('\'"'))
    return out


def strip_comments(s):
    return re.sub(r'(?m)^[ \t]*#.*$', lambda m: ' ' * len(m.group()), s)


def statement(s, i):
    """the code from i to the end of the statement: following lines belong to it while a bracket is open or they begin with a dot"""
    depth, j = 0, i
    while j < len(s):
        c = s[j]
        if c in '([{':
            depth += 1
        elif c in ')]}':
            if depth == 0:
                break
            depth -= 1
        elif c == '\n' and depth == 0 and not re.match(r'\s*(#[^\n]*\n\s*)*&?\.', s[j:j + 400]):
            break
        j += 1
    return s[i:j]


def gitlab(src):
    tpl, tables = templates('GitLab'), set()
    assert {t for t in tpl if t[0] == 'G'} == set(GITLAB), set(tpl) ^ set(GITLAB)
    for t, r in tpl.items():
        if t[0] == 'G':
            tables |= set(GITLAB[t].split())
        else:
            text = r['rows written (by database)']
            tables |= set(re.findall(r'^(?:main|ci|sec): (\w+)', text)) | set(re.findall(r'(\w+)\.\w+ \((?:main|ci|sec)', text))
    doc = docs(src)
    cls = {t: doc.get(t, []) for t in tables}
    owner = {c: t for t, cs in cls.items() for c in cs}
    scopes = {}
    for c in owner:
        rel, names = '/'.join(underscore(x) for x in c.split('::')) + '.rb', set()
        for root in ('app/models', 'ee/app/models', 'ee/app/models/ee'):
            p = os.path.join(src, root, rel)
            if os.path.exists(p):
                names |= set(re.findall(r'^\s*scope :(\w+)', open(p, encoding='utf-8').read(), re.M))
        scopes[c] = names
    pat = {c: re.compile(r'(?<![\w:.])(?:::)?' + re.escape(c) + r'\s*\.\s*(' + '|'.join(list(READ) + sorted(map(re.escape, scopes[c]))) + r')(?![\w?!=])') for c in owner}
    quick = re.compile(r'(?<![\w:.])(?:::)?(' + '|'.join(re.escape(c) for c in sorted(owner, key=len, reverse=True)) + r')\s*\.')
    sites = []
    for root in ('app', 'ee/app', 'lib', 'ee/lib'):
        for d, _, fs in os.walk(os.path.join(src, root)):
            rel = os.path.relpath(d, src).replace(os.sep, '/')
            if re.search(r'/(spec|background_migration|loose_foreign_keys|database/migrations?|mailers/previews|seeders?)(/|$)', rel):
                continue
            for f in fs:
                if not f.endswith(('.rb', '.haml', '.erb', '.rake')):
                    continue
                s = strip_comments(open(os.path.join(d, f), encoding='utf-8').read())
                for c in set(quick.findall(s)):
                    for m in pat[c].finditer(s):
                        if not RWRITE.search(statement(s, m.start())):
                            sites.append(('GitLab', c, f'{rel}/{f}', s.count('\n', 0, m.start()) + 1, m.group(1)))
    return cls, sites


if __name__ == '__main__':
    out = {}
    for app, f, src in (('Sentry', sentry, sys.argv[1]), ('GitLab', gitlab, sys.argv[2])):
        tables, sites = f(src)
        sites = sorted(set(sites))
        used = collections.Counter(x[1] for x in sites)
        print(f'{app}: {len(templates(app))} templates, {len(tables)} tables, {len(sites)} query sites in {len({x[2] for x in sites})} files; '
              f'tables without a site {sum(1 for cs in tables.values() if not any(used[c] for c in cs))}, without a model {sum(1 for cs in tables.values() if not cs)}')
        print('  most queried:', ', '.join(f'{c} {n}' for c, n in used.most_common(12)))
        out[app] = {'tables': {t: cs for t, cs in sorted(tables.items())}, 'sites': [list(x[1:]) for x in sites]}
    with open(sys.argv[3], 'w', encoding='utf-8', newline='\n') as o:             # one line per site
        o.write('{' + ',\n'.join('%s: {"tables": %s,\n"sites": [\n%s\n]}' % (json.dumps(a), json.dumps(r['tables']), ',\n'.join(map(json.dumps, r['sites'])))
                                for a, r in out.items()) + '}\n')
