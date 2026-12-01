import {assertObjectJsonSchema, ToolArgsError, validateJsonSchemaValue} from '@deepseek-ai/dsh-tools';

const text = {type: 'string'};
const integer = {type: 'integer'};
const seconds = {type: 'number'};
const nullable = schema => ({oneOf: [schema, {type: 'null'}]});
const list = items => ({type: 'array', items});
const object = (properties, required = Object.keys(properties)) =>
  ({type: 'object', properties, required, additionalProperties: false});
const error = object({error: text});
const page = {type: 'object', properties: {next_id_index: integer, error: text}};
const excerpt = object({
  text, offset: integer, total_chars: integer, next_offset: integer,
  kind: nullable({type: 'string', enum: ['caption', 'block', 'note']}),
  start: nullable(seconds), end: nullable(seconds), page: nullable(integer), title: nullable(text),
  evidence_type: nullable({type: 'string', enum: ['native', 'visual']}),
  origin: nullable({type: 'string', enum: ['lecture', 'material']}),
  user_locked: nullable({type: 'boolean'}), source_ids: nullable(list(text)),
}, ['text', 'offset', 'total_chars']);

function isSourceId(id, kind) {
  return /^(?:caption:\d+|block:.+)$/.test(id) && (!kind || id.startsWith(kind + ':'));
}

// The schema subset supports named properties, but cannot type the dynamic keys
// of an ID-indexed page. Validate those rows before publishing its presentation.
function pageSources(rows, kind) {
  const ids = [];
  if (kind !== 'note' && Object.hasOwn(rows, 'error') && Object.keys(rows).length !== 1) {
    throw new Error('Invalid course error receipt.');
  }
  for (const [id, row] of Object.entries(rows)) {
    if (kind !== 'note' && (id === 'next_id_index' || id === 'error')) continue;
    if (kind !== 'note' && !isSourceId(id, kind)) throw new Error('Invalid course source ID.');
    const violations = validateJsonSchemaValue(excerpt, row, 'excerpt');
    if (violations.length) throw new Error(violations.join('; '));
    if (row.kind != null && row.kind !== kind) throw new Error('Unexpected course source kind.');
    if (row.source_ids?.some(source => !isSourceId(source))) throw new Error('Invalid course citation ID.');
    if (kind === 'note') ids.push(...(row.source_ids ?? []));
    else ids.push(id);
  }
  return ids;
}

const outputs = {
  search_course_materials: {
    schema: list(object({id: text, title: nullable(text), page: nullable(integer)}, ['id'])),
    kind: 'block',
    sources: rows => rows.map(row => row.id),
  },
  search_transcript_spans: {
    schema: object({total: integer, next_offset: integer,
      spans: list(object({id: text, start: nullable(seconds), total_chars: integer, preview: text},
        ['id', 'total_chars', 'preview']))}),
    kind: 'caption', sources: result => result.spans.map(row => row.id),
  },
  read_material_blocks: {schema: page, kind: 'block', sources: result => pageSources(result, 'block')},
  read_transcript_spans: {schema: page, kind: 'caption', sources: result => pageSources(result, 'caption')},
  read_section_notes: {
    schema: {oneOf: [object({sections: list(text), next_start: integer}, ['sections']),
      object({notes: {type: 'object'}, next_id_index: integer, hint: text}, ['notes']), error]},
    sources: result => pageSources(result.notes ?? {}, 'note'),
  },
  read_material_page: {
    schema: {oneOf: [object({id: text, page: integer, image: text}),
      object({id: text, status: {type: 'string', const: 'deferred'}, hint: text})]},
    kind: 'block', sources: result => result.status === 'deferred' ? [] : [result.id],
  },
};

export function registerCourseTool(registry, schema, rpc) {
  assertObjectJsonSchema(schema.parameters);
  if (!Object.hasOwn(outputs, schema.name)) throw new Error('课程工具未声明回执格式。');
  const output = outputs[schema.name];
  registry.register({
    name: schema.name, description: schema.description, parameters: schema.parameters,
    output: {
      schema: output.schema,
      render: (_args, value) => [{type: 'text', text: JSON.stringify(value)}],
      presentationMeta(_args, value) {
        const ids = output.sources(value);
        if (ids.some(id => !isSourceId(id, output.kind))) throw new Error('Invalid course source ID.');
        return {courseReceipt: 1, source_ids: [...new Set(ids)]};
      },
    },
    async execute(args) {
      const violations = validateJsonSchemaValue(schema.parameters, args, '');
      if (violations.length) throw new ToolArgsError(violations);
      return rpc('tool', {name: schema.name, arguments: args});
    },
  });
}
